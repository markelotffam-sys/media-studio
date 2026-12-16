"""Build a local review, binding decisions to the exact edit and source intervals."""
from importlib.resources import files
import json
from pathlib import Path
import tempfile
from urllib.parse import quote

from ..common import digest, read_json, run, save_json, write_bytes
from ..config import child
from .render import normalized, ranges, stream_timing, subtitle_file, timeline, validate_edit
from .timing import frame_plan, join_durations, output_format


def preview(base, result, parts, edl, size, subtitle, plan):
    """Use the same frame clock and privacy graph as export, even across dissolves."""
    width, height = size
    ratio = min(1, 1280 / width, 720 / height)
    target = {"width": max(2, 2 * round(width * ratio / 2)),
              "height": max(2, 2 * round(height * ratio / 2)), "fps": plan["fps"]}
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        scratch = Path(tmp)
        staged = scratch / "preview.mp4"
        burn = None
        if edl.get("subtitles", {}).get("mode") == "burn":
            burn = scratch / ("captions" + subtitle.suffix.lower())
            burn.write_bytes(subtitle.read_bytes())
        args, _ = normalized(parts, 0, burn, target, scratch=scratch, edl=edl, preview=True)
        run("ffmpeg", "-nostdin", "-v", "error", *args, "-movflags", "+faststart", staged, cwd=scratch)
        if int(stream_timing(staged)["video"]["nb_frames"]) != plan["video_frames"]:
            raise ValueError("Review frame count differs from the edit")
        staged.replace(result)


def marks(entry, a, b):
    windows = [(region.get("kind") or "局部模糊", region["keyframes"][0][0],
                region["keyframes"][-1][0]) for region in entry.get("blur_regions", [])]
    windows.extend(("消音", t, u) for t, u in entry.get("mute_ranges", []))
    return sorted([max(a, t), min(b, u), label] for label, t, u in windows if t < b and u > a)


def review_segments(base, edl, records, plan, fps):
    """Include exclusions (even whole clips) as separate review decisions."""
    segments, proxies = [], {}
    kept = iter(plan["segments"])
    for entry in edl["clips"]:
        ident = entry["id"]
        record = records[ident]
        duration = record["duration"]
        proxy = child(base, "analysis", ident + ".mp4")
        if proxy.is_file():
            proxies[ident] = quote(proxy.relative_to(base).as_posix())
        source = {"source_id": ident, "source_sha256": record["sha256"],
                  "file": record.get("source", record["file"])}
        cursor = 0
        for a, b in ranges(entry, duration):
            if a > cursor:
                segments.append({**source, "keep": False, "start": cursor, "end": a})
            timing = next(kept)
            start = timing["start_frame"]
            segments.append({**source, "keep": True, "start": a, "end": b,
                             "at": float(start / fps), "until": float((start + timing["frames"]) / fps),
                             "overlap": float(timing["overlap"] / fps), "marks": marks(entry, a, b)})
            cursor = b
        if cursor < duration:
            segments.append({**source, "keep": False, "start": cursor, "end": duration})
    for index, segment in enumerate(segments, 1):
        segment["id"] = f"S{index:03d}"
    return segments, proxies


def merge_selection(current, incoming, ids):
    """Omitted decisions survive a partial import. Explicit pending IDs revoke approval."""
    if not isinstance(incoming, dict):
        raise ValueError("Expected a confirmation object")
    for key in ("version", "edl_sha256", "segments", "subtitles_sha256", "preview_sha256"):
        if incoming.get(key) != current[key]:
            raise ValueError(f"Stale review or changed {key}. Generate a new review page")
    yes, pending = incoming.get("confirmed"), incoming.get("pending", [])
    for values in (yes, pending):
        if (not isinstance(values, list) or any(type(k) is not str or k not in ids for k in values)
                or len(values) != len(set(values))):
            raise ValueError("Invalid or unknown review segment IDs")
    if set(yes) & set(pending):
        raise ValueError("Conflicting review decisions")
    return (set(current.get("confirmed", [])) | set(yes)) - set(pending)


def review_page(ws, selection=None):
    base = ws.work("video")
    edit_file = child(base, "edl.json")
    edl_hash = digest(edit_file)
    edl = read_json(edit_file, strict=True)
    validate_edit(edl)
    parts = timeline(base, edl)
    records = {c["id"]: c for c in read_json(child(base, "manifest.json"))["clips"]}
    width, height, fps = output_format(parts, edl.get("target", {}))
    plan = frame_plan(parts, fps, join_durations(edl, len(parts)), edl.get("edges", {}))
    segments, proxies = review_segments(base, edl, records, plan, fps)
    ids = [s["id"] for s in segments]
    subtitle = subtitle_file(base, edl)
    identity = {"version": 1, "edl_sha256": edl_hash, "segments": segments,
                "subtitles_sha256": digest(subtitle) if subtitle else None}

    movie = child(base, "review.preview.mp4")
    session = child(base, "review.confirmation.json")
    page = child(base, "review.html")
    previous = read_json(session, strict=True) if session.is_file() else {}
    cached = (all(previous.get(k) == v for k, v in identity.items()) and movie.is_file()
              and digest(movie) == previous.get("preview_sha256"))
    warnings = []
    if not cached:
        if selection:
            raise ValueError("Stale review: edl_sha256, segments, subtitles or preview changed")
        if previous:
            warnings.append("Changed edit or preview. All decisions reset to pending.")
        preview(base, movie, parts, edl, (width, height), subtitle, plan)
    identity["preview_sha256"] = previous["preview_sha256"] if cached else digest(movie)
    approved = merge_selection(identity, previous, ids) if cached else set()
    if selection:
        incoming = read_json(Path(selection), strict=True)
        approved = merge_selection({**identity, "confirmed": list(approved)}, incoming, ids)
    state = {**identity, "confirmed": [k for k in ids if k in approved],
             "pending": [k for k in ids if k not in approved]}
    data = {"state": state, "seconds": plan["planned_duration"], "fps": str(fps),
            "size": [width, height], "proxies": proxies, "edges": edl.get("edges", {}),
            "subtitle": edl.get("subtitles", {}).get("mode", "none"),
            "subtitle_url": quote(subtitle.relative_to(base).as_posix()) if subtitle else None}
    template = files("media_studio.video").joinpath("review.html").read_text(encoding="utf-8")
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    html = template.replace("<!--REVIEW_DATA-->", encoded)
    if digest(edit_file) != edl_hash or (subtitle and digest(subtitle) != identity["subtitles_sha256"]):
        raise ValueError("Edit changed while building review. Retry review-page")
    save_json(session, state)
    write_bytes(page, html.encode("utf-8"))
    return {"review": str(page), "preview": str(movie), "confirmation": str(session),
            "edl_sha256": edl_hash, "confirmed": state["confirmed"], "pending": state["pending"],
            "warnings": warnings}
