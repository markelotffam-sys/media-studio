"""Offline, selection-scoped crop and tone review. No RAW decoding here."""
from collections import Counter
import json
from pathlib import Path
from urllib.parse import quote

from . import pp3, template
from .decisions import _entries, _geometry, crop_choices, semantic_digest, unique_ids
from .index import catalog
from .render import valid_size
from ..common import digest, read_json, write_bytes
from ..config import child


def _resource(base, relative):
    if not relative:
        raise ValueError("No JPG or embedded preview for this photo")
    path = child(base, relative)
    if not path.is_file():
        raise ValueError(f"Missing review asset: {path.name}")
    return quote(path.relative_to(base).as_posix())


def _frame(row, info, proposal, recipe):
    # EXIF is only a labelled UI estimate. It must never become a PP3 --size.
    meta = row["exif"]
    size = info.get("size")
    source = info.get("source")
    if not valid_size(size):
        size = [meta.get("ExifImageWidth"), meta.get("ExifImageHeight")]
        if not valid_size(size):
            size = [meta.get("ImageWidth"), meta.get("ImageHeight")]
        if meta.get("Orientation") in (5, 6, 7, 8):
            size.reverse()
        source = "estimated"
    known = valid_size(size)
    if not known:
        size = [1, 1]
    if recipe is not None:
        angle = recipe.getfloat("Rotation", "Degree")
        if recipe.getboolean("Crop", "Enabled"):
            if not known:
                raise ValueError("Missing crop dimensions. Re-tune before review")
            rect = [recipe.getint("Crop", k) for k in "XYWH"]
            ratio = recipe["Crop"].get("Ratio") if recipe.getboolean("Crop", "FixedRatio") else None
        else:
            rect, ratio = [0, 0, *size], None
    else:
        angle, ratio = proposal.get("angle", 0), proposal.get("ratio")
        rect = pp3.box(proposal["crop"], size, ratio) if known else [0, 0, 1, 1]
    return {"expected": list(rect[2:]) if known else None,
            "size_source": source if known else "unknown",
            "rect": [v / size[i % 2] for i, v in enumerate(rect)],
            "angle": angle, "ratio": ratio}


def _decision_page(ws, tone, ids=None, groups=None):
    from PIL import Image

    base = ws.work("photo")
    session = read_json(child(base, "session.json"), strict=True)
    selection = read_json(child(base, "selection.json"), strict=True)
    if selection["selected"] != session["selected"]:
        raise ValueError("Selection changed. Import the current selection first")
    selected = unique_ids(session["selected"])
    rows = catalog(ws)
    grouping = read_json(Path(groups), strict=True) if groups else {}
    if (not isinstance(grouping, dict) or not grouping.keys() <= rows.keys()
            or not all(isinstance(v, str) and v.strip() for v in grouping.values())):
        raise ValueError("Expected a JSON object mapping photo IDs to group names")
    header = {"stage": "tone_review" if tone else "crop_review",
              "selection_sha256": semantic_digest(selection)}
    proposals = read_json(child(base, "crop_proposals.json"), strict=True)
    refs = _entries(proposals)
    if tone:
        crop_doc = read_json(child(base, "crop_decisions.json"), strict=True)
        draft_doc = read_json(child(base, "draft_check.json"), strict=True)
        header.update(crop_decisions_sha256=semantic_digest(crop_doc),
                      drafts_sha256=semantic_digest(draft_doc))
        drafts = _entries(draft_doc)
        crop_items = _entries(crop_doc["photos"])
        candidates = set(drafts) & set(session.get("drafts", {}))
    else:
        header["proposals_sha256"] = semantic_digest(proposals)
        candidates = set(refs)
        previous_choices = crop_choices(session)
    subset = unique_ids(ids) if ids is not None else [i for i in selected if i in candidates]
    if not subset or not set(subset) <= set(selected) & candidates:
        raise ValueError("Choose selected IDs with prepared proposals or drafts for this stage")
    repeats = Counter(rows[i].get("burst_group_id") for i in subset)
    cards = []
    for ident in subset:
        row, proposal = rows[ident], refs[ident]
        if not row["raw"] or proposal.get("raw_sha256", row["raw_sha256"]) != row["raw_sha256"]:
            raise ValueError(f"Missing RAW or stale proposal for {ident}")
        burst = row.get("burst_group_id")
        default = f"连续画面 {burst}" if burst and repeats[burst] > 1 else "单张"
        label = (grouping.get(ident) or proposal.get("title") or proposal.get("group")
                 or row.get("scene") or default)
        card = {"id": ident, "label": Path(row["raw"]).stem, "group": str(label),
                "preview": _resource(base, row["preview"]), "iso": row["exif"].get("ISO"),
                "flagged": row.get("recommendation") == "reject", "note": proposal.get("note", "")}
        recipe = None
        info = session.get("dimensions", {}).get(ident, {})
        if tone:
            ref, stamp = drafts[ident], session["drafts"][ident]
            if crop_items.get(ident, {}).get("choice") not in ("original", "suggested"):
                raise ValueError(f"Unconfirmed crop for {ident}")
            file = child(base, "recipes", ident + ".pp3")
            image = child(base, "tuned", ident + ".jpg")
            if not (digest(file) == stamp["recipe"] == ref["recipe_sha256"]
                    and digest(image) == stamp.get("preview", ref["preview_sha256"]) == ref["preview_sha256"]
                    and row["raw_sha256"] == stamp["raw"] == ref["raw_sha256"]
                    and ref.get("engine") == stamp.get("engine")):
                raise ValueError(f"Stale draft for {ident}. Re-tune before review")
            recipe = pp3.load(file)
            card.update(recipe_sha256=stamp["recipe"], ev=recipe.getfloat("Exposure", "Compensation"),
                        image=_resource(base, f"tuned/{ident}.jpg"), note=ref.get("note", ""))
            if not info and ref.get("rect") and ref.get("expected"):
                # A legacy measured draft can still provide a coordinate system.
                info = {"size": [round(n / fraction) for n, fraction in
                                 zip(ref["expected"], ref["rect"][2:])], "source": "estimated"}
            prior = session.get("tone_choices", {}).get(ident)
            if prior and prior["recipe_sha256"] == stamp["recipe"]:
                card["memo"] = prior.get("memo", "")
                if prior["choice"] != "approve":
                    card["choice"] = prior["choice"]
            if session["final"].get(ident) == stamp:
                card["choice"] = "approve"
        else:
            prior = previous_choices.get(ident)
            if prior:
                choice = prior["choice"]
                if choice in ("pending", "defer") or _geometry(proposal, choice) == session["framing"].get(ident):
                    card.update(choice=choice, memo=prior.get("memo", ""))
            image = child(base, proposal["comparison"])
            if proposal.get("comparison_sha256") and digest(image) != proposal["comparison_sha256"]:
                raise ValueError(f"Changed crop preview for {ident}")
            card["image"] = _resource(base, proposal["comparison"])
        card.update(_frame(row, info, proposal, recipe))
        with Image.open(image) as im:
            card["width"] = im.width if tone else (im.width - 12) // 2
            card["height"] = im.height
        cards.append(card)
    payload = {"header": header, "cards": cards, "key": semantic_digest([header, cards])}
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    title = "RAW 试调" if tone else "构图确认"
    html = template("decision_review.html").replace("__TITLE__", title).replace("__PAYLOAD__", encoded)
    dest = child(base, "tune_review.html" if tone else "crop_review.html")
    write_bytes(dest, html.encode("utf-8"))
    shown = set(subset)
    return {"review": str(dest), "count": len(cards), "groups": len(set(c["group"] for c in cards)),
            "omitted": [i for i in selected if i not in shown], **header}


def crop_review(ws, ids=None, groups=None):
    return _decision_page(ws, False, ids, groups)


def tune_review(ws, ids=None, groups=None):
    return _decision_page(ws, True, ids, groups)
