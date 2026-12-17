"""Read only fixed official publication pages. Never fetch linked media."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from html.parser import HTMLParser
import re
from urllib.request import build_opener, HTTPRedirectHandler, Request

from .sources import SourceReadResult

CST = timezone(timedelta(hours=8))
SOURCES = {"netease": "https://dream.163.com/news/",
           "taptap": "https://www.taptap.cn/app/187661/topic?type=official"}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 Wangchuan-Review/1.0"})
    with build_opener(_NoRedirect).open(request, timeout=6) as response:
        raw = response.read(3_000_001)
        if len(raw) > 3_000_000:
            raise ValueError("公告页面过大")
        return raw.decode("utf-8")


class _Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.lines = []
        self.title = []
        self.heading = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "h1":
            self.title.clear()
            self.heading = True
        if tag == "div" and (self.depth or set(attrs.get("class", "").split()) &
                             {"artText", "article__content", "article-content"}):
            self.depth += 1
        if self.depth and tag == "img":
            digest = hashlib.sha256((attrs.get("src") or "").encode()).hexdigest()
            self.lines.append(f"\n[图片待核 · 地址指纹 {digest}]\n")
        if self.depth and tag == "br":
            self.lines.append("\n")

    def handle_endtag(self, tag):
        if tag == "h1":
            self.heading = False
        if self.depth and tag == "div":
            self.depth -= 1
        if self.depth and tag in ("p", "h2", "h3", "li"):
            self.lines.append("\n")

    def handle_data(self, data):
        if self.heading:
            self.title.append(data)
        if self.depth:
            self.lines.append(data)

    def body(self):
        return "\n".join(s.strip() for s in "".join(self.lines).splitlines() if s.strip())


class OfficialAdapter:
    def __init__(self, fetch):
        self.fetch = fetch

    def read(self, source):
        page = self.fetch(source["url"])
        if source["platform"] == "taptap":
            yield from _tap_posts(page)
            return
        links = re.findall(r'href=["\'](https://dream\.163\.com/news/(\d{8})/\d+_\d+\.html)["\']', page)
        for url, date in list(dict.fromkeys(links))[:10]:
            published = datetime.strptime(date, "%Y%m%d").replace(tzinfo=CST)
            article = _Article()
            try:
                article.feed(self.fetch(url))
            except (OSError, ValueError, KeyError):
                yield SourceReadResult("error", url=url, detail="正文获取失败")
                continue
            yield SourceReadResult("success", "".join(article.title), url, article.body(),
                                   published.astimezone(timezone.utc).isoformat())


def _tap_posts(page):
    # Nuxt serializes data as an indexed table. Do not evaluate page JavaScript.
    match = re.search(r'id="__NUXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not match:
        return
    table = json.loads(match[1])

    def field(record, key, default=None):
        i = record.get(key, -1)
        return table[i] if type(i) is int and 0 <= i < len(table) else default

    for post in table:
        if not isinstance(post, dict) or field(post, "is_official") is not True:
            continue
        app = field(field(post, "author", {}), "app", {})
        mid = field(post, "id_str", "")
        if field(app, "id") != 187661 or not re.fullmatch(r"\d{10,24}", mid):
            continue
        topic = field(post, "topic", {})
        title = field(topic, "title", "")
        body = field(topic, "summary", "")
        for index in field(topic, "footer_images", []):
            ref = field(table[index], "original_url") or field(table[index], "url", "")
            body += f"\n[图片待核 · 地址指纹 {hashlib.sha256(ref.encode()).hexdigest()}]"
        published = datetime.fromtimestamp(field(post, "publish_time"), timezone.utc)
        yield SourceReadResult("success", title, f"https://www.taptap.cn/moment/{mid}",
                               body, published.isoformat())


def classify(doc):
    title = doc["title"]
    text = title + "\n" + doc["text"]
    if doc["status"] != "success":
        return "正文缺失", ""
    if re.search("渠道服|渠道客户端|客户端迁移|渠道转移|账号迁移", title):
        return "资讯待核", ""
    if re.search("延期|推迟|延长维护|撤回|回滚", text):
        kind = "延期或撤回"
    elif re.search("更新公告|维护公告|热修|平衡调整|不停服更新|技能调整|战斗修复|禁用|解禁", text):
        kind = "正式公告"
    elif re.search("饰品|外观|照影|福利|返场|卡牌外框", title):
        return "外观福利", ""
    elif re.search("预告|前瞻|即将|将于|曝光|新名士", text):
        kind = "前瞻"
    else:
        return "资讯待核", ""
    date = re.search(r"(\d{1,2})月(\d{1,2})日\s*(?:(\d{1,2})[:：](\d{2}))?", text)
    if not date or (kind == "前瞻" and not re.search("上线|开放|维护|参战", text)):
        return kind, ""
    published = datetime.fromisoformat(doc["published_at"]).astimezone(CST)
    try:
        month, day, hour, minute = map(int, date.groups("0"))
        year = published.year + int(published.month == 12 and month == 1)
        return kind, datetime(year, month, day, hour, minute, tzinfo=CST).astimezone(timezone.utc).isoformat()
    except ValueError:
        return kind, ""
