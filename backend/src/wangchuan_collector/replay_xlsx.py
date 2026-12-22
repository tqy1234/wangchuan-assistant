"""In-memory XLSX for the local replay page, with no Office or template dependency."""
from io import BytesIO
from itertools import chain
import re
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from wangchuan_replay.reporting import display_time
from .match_sheet import frame_times

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_OVERVIEW = ("局号", "时间", "我方", "对方", "模式", "版本", "赛果", "审核状态")
_DETAIL = ("局号", "我方", "阶段", "轮次", "对方", "帧号", "证据时间", "状态", "待核原因")
_PHASES = {"ban": "禁用", "pick": "选人", "bench": "下阵", "lineup": "最终阵容"}
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _side(match, side, value):
    if value and match["our_screen_side"] == "unknown":
        return ("左侧 · " if side == "our" else "右侧 · ") + value
    return value


def _details(matches):
    for match in matches:
        for row in match["rows"]:
            ours = _side(match, "our", "、".join(row["our"]))
            theirs = _side(match, "opponent", "、".join(row["opponent"]))
            pairs = frame_times(row)
            if len(pairs) > 1:
                frames = "\n".join(str(frame) for frame, _ in pairs)
                times = "\n".join(time for _, time in pairs)
            else:
                frames, times = pairs[0] if pairs else (None, "")
            yield (match["number"], ours, _PHASES[row["phase"]], row["turn_no"], theirs,
                   frames, times, row["status"], row["reason"])


def _overview(match):
    def player(side):
        data = match[side]
        return _side(match, side, "\n".join(filter(None, (data["name"], data["server"]))))

    result = {"win": "胜", "loss": "负"}.get(match["result"], "未知")
    if match["result_source"]:
        result += f'（{match["result_source"]}）'
    return (match["number"], display_time(match["time"]), player("our"), player("opponent"),
            match["mode"], match["version"], result, match["review_status"])


def _cell(ref, value, style):
    attrs = f'r="{ref}" s="{style}"'
    if value is None:
        return f'<c {attrs}/>'
    if isinstance(value, int):
        return f'<c {attrs}><v>{value}</v></c>'
    # Explicit inline strings keep formula-like prefixes literal in Excel.
    value = _INVALID_XML.sub("", value)
    return f'<c {attrs} t="inlineStr"><is><t xml:space="preserve">{escape(value)}</t></is></c>'


def _line_count(value, width):
    # Reserve space for padding. Most Chinese characters occupy two Latin digits.
    room = width - 3
    lines = str(value).split("\n")
    return sum(1 + max(0, sum(1 if c.isascii() else 2 for c in line) - 1) // room for line in lines)


def _sheet(header, widths, rows):
    parts = [f"""<worksheet xmlns="{_MAIN}">
<sheetViews><sheetView workbookViewId="0" showGridLines="0">
  <pane xSplit="1" ySplit="1" topLeftCell="B2" activePane="bottomRight" state="frozen"/>
  <selection pane="bottomRight" activeCell="B2" sqref="B2"/>
</sheetView></sheetViews><cols>"""]
    for i, width in enumerate(widths, 1):
        parts.append(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>')
    parts.append('</cols><sheetData>')
    for i, row in enumerate(chain([header], rows), 1):
        lines = max(_line_count(value, width) for value, width in zip(row, widths, strict=True))
        height = 32 if i == 1 else min(408, max(40, 18 * lines + 6))
        parts.append(f'<row r="{i}" ht="{height}" customHeight="1">')
        for col, value in enumerate(row):
            ref = f"{chr(65 + col)}{i}"
            style = {"我方": 2, "对方": 3}.get(value, 1) if i == 1 else 4 + i % 2
            parts.append(_cell(ref, value, style))
        parts.append('</row>')
    parts.append(f'</sheetData><autoFilter ref="A1:{ref}"/></worksheet>')
    return "".join(parts)


def _styles():
    # Excel reserves the first two fill IDs for none and gray125.
    fills = "".join(f'<fill><patternFill patternType="solid"><fgColor rgb="FF{color}"/>'
                    f'<bgColor indexed="64"/></patternFill></fill>'
                    for color in ("203752", "116962", "904626", "F0F5F9"))
    formats = "".join(
        f'<xf numFmtId="0" fontId="{font}" fillId="{fill}" borderId="0" xfId="0" '
        'applyFont="1" applyFill="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
        for font, fill in ((1, 2), (1, 3), (1, 4), (0, 0), (0, 5))
    )
    return f"""<styleSheet xmlns="{_MAIN}">
<fonts count="2">
  <font><name val="Microsoft YaHei"/><sz val="11"/><color rgb="FF203752"/></font>
  <font><name val="Microsoft YaHei"/><b/><sz val="11"/><color rgb="FFFFFFFF"/></font>
</fonts>
<fills count="6">
  <fill><patternFill patternType="none"/></fill>
  <fill><patternFill patternType="gray125"/></fill>{fills}
</fills>
<borders count="1"><border/></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="6"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>{formats}</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def export_xlsx(matches: list[dict]) -> bytes:
    """Export the supplied report snapshot without reopening the live store."""
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as book:
        book.writestr("[Content_Types].xml", f"""
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="{_MIME}.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="{_MIME}.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet2.xml" ContentType="{_MIME}.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="{_MIME}.styles+xml"/>
</Types>""")
        book.writestr("_rels/.rels", f"""
<Relationships xmlns="{_PACKAGE}">
  <Relationship Id="rId1" Type="{_RELS}/officeDocument" Target="xl/workbook.xml"/>
</Relationships>""")
        book.writestr("xl/workbook.xml", f"""
<workbook xmlns="{_MAIN}" xmlns:r="{_RELS}">
  <bookViews><workbookView/></bookViews>
  <sheets>
    <sheet name="对阵总览" sheetId="1" r:id="rId1"/>
    <sheet name="逐轮明细" sheetId="2" r:id="rId2"/>
  </sheets>
</workbook>""")
        book.writestr("xl/_rels/workbook.xml.rels", f"""
<Relationships xmlns="{_PACKAGE}">
  <Relationship Id="rId1" Type="{_RELS}/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="{_RELS}/worksheet" Target="worksheets/sheet2.xml"/>
  <Relationship Id="rId3" Type="{_RELS}/styles" Target="styles.xml"/>
</Relationships>""")
        book.writestr("xl/styles.xml", _styles())
        book.writestr("xl/worksheets/sheet1.xml", _sheet(
            _OVERVIEW, (11, 33, 24, 24, 18, 19, 24, 18), map(_overview, matches)))
        book.writestr("xl/worksheets/sheet2.xml", _sheet(
            _DETAIL, (11, 28, 15, 11, 28, 12, 33, 15, 35), _details(matches)))
    return output.getvalue()
