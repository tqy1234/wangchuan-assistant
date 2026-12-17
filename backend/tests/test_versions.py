from datetime import datetime, timedelta, timezone

from wangchuan_research.versions import VersionBook

NOW = datetime(2026, 12, 17, 10, tzinfo=timezone.utc)
SCOPE = ("国服", "target")
URL = "https://dream.163.com/news/20260129/30120_1284515.html"


def test_old_official_list_is_not_fresh_and_article_excludes_recommendations(tmp_path):
    pages = {
        "https://dream.163.com/news/": f'<a href="{URL}">1月29日版本更新公告</a>',
        URL: '<h1>1月29日版本更新公告</h1><div class="article-content"><p>金戈规则调整</p></div>推荐内容',
    }
    book = VersionBook(tmp_path, clock=lambda: NOW)
    result = book.sync_notices("netease", fetch=pages.__getitem__)
    assert result["added"] == 1 and result["coverage"] == "stale"
    assert book.notices()[0]["text"] == "金戈规则调整"
    assert book.sync_notices("netease", fetch=pages.__getitem__)["added"] == 0


def test_only_official_posts_count_and_previews_are_not_confirmations(tmp_path):
    import json

    def tap(title, author=187661):
        records = [{"is_official": 1, "author": 2, "topic": 5, "id_str": 8, "publish_time": 9},
                   True, {"app": 3}, {"id": 4}, author, {"title": 6, "summary": 7},
                   title, "全新天品名士将于12月18日正式上线", "881604547858925664", int(NOW.timestamp())]
        return '<script id="__NUXT_DATA__">' + json.dumps(records) + '</script>'

    book = VersionBook(tmp_path, clock=lambda: NOW)
    assert book.sync_notices("taptap", fetch=lambda _: tap("预告", 42))["coverage"] == "incomplete"
    assert book.notices() == []
    assert book.sync_notices("taptap", fetch=lambda _: tap("新名士前瞻"))["added"] == 1
    assert book.notices()[0]["kind"] == "前瞻"
    assert book.notices()[0]["window"] == "2026-12-17T16:00:00+00:00"
    assert book.sync_notices("taptap", fetch=lambda _: tap("外观情报"))["revised"] == 1
    assert [n["kind"] for n in book.notices()] == ["外观福利", "前瞻"]


def test_closed_open_intervals_and_current_freshness(tmp_path):
    now = NOW
    book = VersionBook(tmp_path, clock=lambda: now)
    first = (NOW - timedelta(days=2)).isoformat()
    before = (NOW - timedelta(seconds=1)).isoformat()
    cut = NOW.isoformat()
    assert book.resolve(*SCOPE, first, first)["status"] != "verified"
    old = book.confirm(*SCOPE, first, "游戏内公告第一版")
    new = book.confirm(*SCOPE, cut, "热修公告", changes=["本次调整"])
    assert book.resolve(*SCOPE, before, before)["version_id"] == old
    assert book.resolve(*SCOPE, before, before, current=True)["status"] != "verified"
    assert book.resolve(*SCOPE, before, cut)["status"] != "verified"
    assert book.resolve("其他服", "target", cut, cut)["status"] != "verified"
    assert book.resolve(*SCOPE, "", "")["status"] != "verified"
    result = book.resolve(*SCOPE, cut, cut, current=True)
    assert result["version_id"] == new and result["changes"] == ["本次调整"]
    now += timedelta(minutes=61)
    assert book.resolve(*SCOPE, cut, cut, current=True)["status"] != "verified"
    assert book.resolve(*SCOPE, cut, cut)["version_id"] == new
    book.confirm(*SCOPE, before, "生效时刻更正", version_id=new)
    assert book.resolve(*SCOPE, before, cut)["version_id"] == new
    assert book.resolve(*SCOPE, cut, cut)["fingerprint"] != result["fingerprint"]


def test_maintenance_blocks_when_due_and_correction_requires_review(tmp_path):
    now = NOW
    book = VersionBook(tmp_path, clock=lambda: now)
    url = URL.replace("20260129", "20261217")
    pages = {"https://dream.163.com/news/": f'<a href="{url}">公告</a>',
             url: '<h1>维护公告</h1><div class="artText">12月17日18:30更新</div>'}
    cut = NOW.isoformat()
    version = book.confirm(*SCOPE, cut, "游戏内核实")
    book.sync_notices("netease", fetch=pages.__getitem__)
    assert book.resolve(*SCOPE, cut, cut, current=True)["status"] == "verified"
    now += timedelta(minutes=30)
    assert book.resolve(*SCOPE, cut, cut, current=True)["status"] == "pending"
    book.confirm(*SCOPE, cut, "核实延期", version_id=version)
    assert book.resolve(*SCOPE, cut, cut, current=True)["status"] == "verified"
    pages[url] = '<h1>热修公告更正</h1><div class="artText">今日热修</div>'
    book.sync_notices("netease", fetch=pages.__getitem__)
    assert book.resolve(*SCOPE, cut, cut, current=True)["status"] == "pending"


def test_balance_details_distinguish_mixed_missing_values_and_images(tmp_path):
    pages = {"https://dream.163.com/news/": f'<a href="{URL}">公告</a>',
             URL: '<h1>版本更新公告</h1><div class="artText"><p>【甲】攻击时，伤害从20%提升至30%，防御由10降至5</p>'
                  '<p>【乙】技能暴击调整为25%</p><img src="x"><p>福利礼包</p></div>'}
    book = VersionBook(tmp_path, clock=lambda: NOW)
    book.sync_notices("netease", fetch=pages.__getitem__)
    rows = book.balance(book.notices()[0], pool=["乙"])
    assert rows[0]["object"] == "乙" and rows[0]["old"] == "旧值未披露"
    assert rows[0]["new"] == "25%" and rows[0]["in_pool"]
    assert rows[1]["old"] == "20%、10" and rows[1]["new"] == "30%、5"
    assert "攻击时" in rows[1]["text"] and rows[1]["url"] == URL
    assert rows[2]["status"] == "图片待核"
    assert len(rows) == 3


def test_archived_notices_and_hidden_page_title_do_not_override_newer_version(tmp_path):
    pages = {"https://dream.163.com/news/": f'<a href="{URL}">公告</a>',
             URL: '<h1 style="display:none">官方站点新名士上线</h1><h1 class="artTitle">1月29日版本更新公告</h1>'
                  '<div class="artText">1月29日10:00更新</div>'}
    book = VersionBook(tmp_path, clock=lambda: NOW)
    book.confirm(*SCOPE, NOW.isoformat(), "游戏实装")
    book.sync_notices("netease", fetch=pages.__getitem__)
    assert book.notices()[0]["title"] == "1月29日版本更新公告"
    assert book.resolve(*SCOPE, NOW.isoformat(), NOW.isoformat(), current=True)["status"] == "verified"


def test_unresolved_maintenance_blocks_intervals_from_window_or_discovery(tmp_path):
    now = NOW
    book = VersionBook(tmp_path, clock=lambda: now)
    start = now.isoformat()
    vid = book.confirm(*SCOPE, start, "游戏内核实")
    url = URL.replace("20260129", "20261217")
    pages = {"https://dream.163.com/news/": f'<a href="{url}">公告</a>',
             url: '<h1>维护公告</h1><div class="artText">12月17日18:30更新</div>'}
    book.sync_notices("netease", fetch=pages.__getitem__)
    now += timedelta(minutes=30)
    cut = now.isoformat()
    assert book.resolve(*SCOPE, start, start)["version_id"] == vid
    assert not book.resolve(*SCOPE, start, cut)["version_id"]
    assert not book.resolve(*SCOPE, cut, cut)["version_id"]
    book.confirm(*SCOPE, start, "延期", version_id=vid)
    now += timedelta(minutes=1)
    pages[url] = '<h1>热修公告</h1><div class="artText">紧急更新</div>'
    book.sync_notices("netease", fetch=pages.__getitem__)
    assert book.resolve(*SCOPE, cut, cut)["version_id"] == vid
    assert not book.resolve(*SCOPE, cut, now.isoformat())["version_id"]


def test_cosmetics_do_not_renew_battle_coverage(tmp_path):
    now = NOW
    book = VersionBook(tmp_path, clock=lambda: now)
    book.confirm(*SCOPE, now.isoformat(), "游戏内核实")
    now += timedelta(minutes=61)
    url = URL.replace("20260129", "20261217")
    pages = {"https://dream.163.com/news/": f'<a href="{url}">公告</a>',
             url: '<h1>外观情报</h1><div class="artText">限时返场</div>'}
    book.sync_notices("netease", fetch=pages.__getitem__)
    assert book.resolve(*SCOPE, now.isoformat(), now.isoformat(), current=True)["status"] == "pending"
