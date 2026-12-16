from base64 import b64encode
from html import escape
from itertools import groupby

from . import template
from .decisions import import_decisions
from .index import catalog
from ..common import read_json, write_bytes
from ..config import child


INLINE_PREVIEW_LIMIT = 80


def card(base, row, selected, *, embed=True):
    def text(value):
        return escape(str(value), quote=True)

    ident = text(row["id"])
    name = text(row["jpg"] or row["raw"])
    preview = '<div class="missing">无预览</div>'
    if row["preview"]:
        preview_file = child(base, row["preview"])
        if embed:
            image = b64encode(preview_file.read_bytes()).decode("ascii")
            src = f"data:image/jpeg;base64,{image}"
        else:
            src = text(row["preview"])
        preview = (f'<button type="button" class="zoom" aria-label="放大 {name}">'
                   f'<img loading="lazy" decoding="async" alt="{name}" src="{src}">'
                   '<span>放大 ↗</span></button>')
    exif = row["exif"]
    stats = row["quality"]
    shutter = exif.get("ExposureTime")
    if isinstance(shutter, (int, float)) and 0 < shutter < 0.5:
        shutter = f"1/{round(1/shutter)}"
    info = (f'{text(exif.get("FocalLength", "—"))}mm · f/{text(exif.get("FNumber", "—"))}'
            f' · {text(shutter or "—")}s')
    iso = text(exif.get("ISO", "—"))
    checked = " checked" if row["id"] in selected else ""
    badge = text(row["recommendation"])
    reasons = text(" / ".join(row["reasons"]))
    quality = ("无质量评分" if not stats else
               f'清晰度 {stats["sharpness"]:.1f} · 溢出 {stats["highlights"]:.1%} · 死黑 {stats["blacks"]:.1%}')
    taken = (row.get("taken") or "时间未知").replace("T", " ")
    if "." in taken:
        taken = taken.rstrip("0").rstrip(".")
    count = exif.get("ShutterCount")
    shot = f" · 快门序号 {text(count)}" if count is not None else ""
    return (f'<article data-rec="{badge}" data-name="{name}">{preview}'
            f'<label><input type="checkbox" value="{ident}"{checked}> <strong>{name}</strong>'
            f'<small class="taken">{text(taken)}{shot}</small>'
            f'<small class="params">{info} · ISO {iso}</small><small>{quality}</small>'
            f'<span class="note"><b class="{badge}">{badge}</b> · {reasons}</span>'
            f'<small><code>{ident}</code> · {text(row["status"])}</small></label></article>')


def review_groups(rows):
    """Pack adjacent single shots together without calling a singleton a burst."""
    singles = []
    for number, entries in groupby(rows, key=lambda r: r["burst_group_id"]):
        group = list(entries)
        if len(group) == 1:
            singles.extend(group)
            continue
        if singles:
            yield "单张", singles
            singles = []
        yield f"连续画面 {int(number):03}", group
    if singles:
        yield "单张", singles


def review_page(ws, selection=None):
    base = ws.work("photo")
    rows = catalog(ws)
    path = child(base, "session.json")
    if selection:
        import_decisions(ws, selection, selection_only=True)
    session = read_json(path)
    selected = set(session["selected"])
    embed = len(rows) <= INLINE_PREVIEW_LIMIT
    sections = []
    for title, entries in review_groups(rows.values()):
        cards = "".join(card(base, row, selected, embed=embed) for row in entries)
        sections.append(f'<div class="group"><h2>{title} <small>{len(entries)} 张</small></h2>'
                        f'<section>{cards}</section></div>')
    html = template("review.html").replace("<!--CARDS-->", "\n".join(sections))
    result = child(base, "review.html")
    write_bytes(result, html.encode("utf-8"))
    return {"review": str(result), "selected": session["selected"], "embedded_previews": embed}
