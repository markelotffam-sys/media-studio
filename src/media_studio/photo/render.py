from html import escape
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import tempfile

from . import pp3
from .decisions import remember, semantic_digest, unique_ids
from .verification import FORMATS
from .stats import StageStats
from .index import RAW, catalog, source_dir
from ..common import digest, find_tool, read_json, run, save_json, write_bytes
from ..config import child


def crop_preview(ws, ident, crop, angle=0, ratio=None):
    try:
        from PIL import Image, ImageDraw, ImageOps
    except ImportError as exc:
        raise RuntimeError("Install Pillow for crop comparisons") from exc
    base = ws.work("photo")
    row = catalog(ws)[ident]
    if not row["preview"] or not -45 <= angle <= 45:
        raise ValueError("A review image and an angle within ±45 degrees are required")
    with Image.open(child(base, row["preview"])) as source:
        # Both Pillow and RawTherapee's Rotation.Degree are counterclockwise positive.
        image = source.convert("RGB").rotate(angle, resample=Image.Resampling.BICUBIC)
    x, y, w, h = pp3.box(crop, image.size, ratio)
    rect = x, y, x + w, y + h
    cropped = image.crop(rect)
    right = ImageOps.contain(cropped, image.size, Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(image)
    draw.rectangle((x, y, x + w - 1, y + h - 1), outline="#62efc4", width=3)
    for part in (1 / 3, 2 / 3):
        draw.line((x + w * part, y, x + w * part, y + h), fill="white", width=1)
        draw.line((x, y + h * part, x + w, y + h * part), fill="white", width=1)
    panel = Image.new("RGB", (image.width * 2 + 12, image.height), "#181818")
    panel.paste(image)
    panel.paste(right, (image.width + 12 + (image.width - right.width) // 2,
                        (image.height - right.height) // 2))
    stream = BytesIO()
    panel.save(stream, "JPEG", quality=94)
    output = child(base, "crops", ident + ".jpg")
    write_bytes(output, stream.getvalue())
    path = child(base, "crop_proposals.json")
    proposals = read_json(path, strict=True) if path.exists() else []
    item = {"id": ident, "angle": angle, "angle_convention": "ccw-positive",
            "crop": list(crop), "ratio": ratio, "raw_sha256": row["raw_sha256"],
            "comparison": output.relative_to(base).as_posix(), "comparison_sha256": digest(output)}
    previous = next((p for p in proposals if p["id"] == ident), None)
    if previous is None:
        proposals.append(item)
    else:
        previous.update(item)
    remember(base, path, proposals)
    return {"comparison": str(output), "crop": crop, "angle": angle, "ratio": ratio}


def develop(raw, profile, output, kind):
    flags = FORMATS[kind]
    output.parent.mkdir(parents=True, exist_ok=True)
    # A Windows move out of a private TemporaryDirectory retains its owner-only ACL.
    # Reserve a sibling with the destination's inherited permissions. -Y only
    # applies to this empty scratch file, never to a user's existing image.
    # RT normalizes .tiff to .tif even with an explicit -o. Publish to the
    # requested .tiff only after checking the actual file the engine writes.
    suffix = ".tif" if kind == "tiff" else ".jpg"
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=suffix, delete=False) as temp:
        result = Path(temp.name)
    try:
        run("rawtherapee-cli", "-Y", "-o", result, "-p", profile, *flags, "-c", raw)
        if not result.is_file() or not result.stat().st_size:
            raise RuntimeError("RawTherapee produced no image")
        result.replace(output)
    finally:
        result.unlink(missing_ok=True)


@lru_cache(maxsize=8)
def _binary_version(path, mtime, length, ctime):
    # Fingerprint the actual build, including unversioned executables on PATH.
    return digest(path)


def engine_info():
    engine = find_tool("rawtherapee-cli")
    if not engine:
        raise RuntimeError("Missing rawtherapee-cli. Run media-studio doctor")
    binary = Path(engine).resolve()
    stat = binary.stat()
    build = _binary_version(binary, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)
    version = binary.parent.name
    return {"path": str(binary), "mtime_ns": stat.st_mtime_ns, "bytes": stat.st_size,
            "version": version if version.replace(".", "").isdigit() else build, "sha256": build}


def size_key(row, engine):
    meta = row["exif"]
    return {"engine": engine, "raw_size": row.get("raw_size"),
            "camera": {k: meta.get(k) for k in ("Make", "Model", "Orientation", "ImageWidth",
                       "ImageHeight", "ExifImageWidth", "ExifImageHeight", "Compression",
                       "BitsPerSample", "CropMode", "RawImageSize")},
            "suffix": Path(row["raw"]).suffix.lower()}


def valid_size(size):
    return (isinstance(size, (list, tuple)) and len(size) == 2
            and all(type(n) is int and n > 0 for n in size))


def dimensions(base, raw, row, engine, *, override=None, infer=False, stats=None):
    """Only actual decoder measurements can populate the shared sample cache."""
    raw_hash = row["raw_sha256"]
    key = size_key(row, engine)
    if override is not None:
        if not valid_size(override):
            raise ValueError("Expected positive integer dimensions")
        if stats is not None:
            stats["size_overrides"] += 1
        return {"source": "override", "size": list(override), "key": key}
    cache = child(base, "dimensions", raw_hash + ".json")
    sample = child(base, "dimensions", "samples", semantic_digest(key) + ".json")
    meta = key["camera"]
    share = (meta["Model"] and meta["Orientation"] in (1, 3, 6, 8)
             and valid_size(key["raw_size"]) and meta["ExifImageWidth"] and meta["ExifImageHeight"])
    if cache.is_file():
        info = read_json(cache, strict=True)
        if (info.get("key") == key and info.get("sample_raw") == raw_hash
                and info.get("source") == "measured" and valid_size(info.get("size"))):
            if stats is not None:
                stats["size_cache_hits"] += 1
            return info
    prior = read_json(sample, strict=True) if share and sample.is_file() else {}
    if (infer and prior.get("key") == key and prior.get("source") == "measured"
            and not prior.get("ambiguous") and valid_size(prior.get("size"))):
        if stats is not None:
            stats["size_inferred"] += 1
        return dict(prior, source="inferred")
    try:
        from PIL import Image
        with tempfile.TemporaryDirectory(dir=base) as folder:
            profile = Path(folder) / "neutral.pp3"
            probe = Path(folder) / "full.jpg"
            pp3.save(pp3.load(), profile)
            develop(raw, profile, probe, "jpg")
            with Image.open(probe) as image:
                size = list(image.size)
    except (ImportError, OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot measure RAW dimensions for {raw.name}. "
                         f"Use --size WIDTH HEIGHT after verification. {exc}") from exc
    if stats is not None:
        stats["size_measurements"] += 1
    result = {"source": "measured", "sample_raw": raw_hash, "size": size, "key": key}
    save_json(cache, result)
    if share and not prior.get("ambiguous"):
        save_json(sample, {"ambiguous": True} if prior and prior.get("size") != size else result)
    return result


def render_size(base, raw, raw_hash):
    """Compatibility entry point for a single verified RAW."""
    row = {"raw": raw.name, "raw_sha256": raw_hash, "exif": {}}
    return dimensions(base, raw, row, engine_info())["size"]


def original(ws, row, root=None):
    if not row["raw"]:
        raise ValueError("JPG-only photos cannot be developed")
    raw = child(root or source_dir(ws), row["raw"])
    if raw.suffix.lower() not in RAW or digest(raw) != row["raw_sha256"]:
        raise ValueError("Original RAW has changed. Re-index and review again")
    return raw


def compare(base, row, tuned):
    before = "<p>无机内预览</p>"
    if row["preview"]:
        before = f'<img src="../{escape(child(base, row["preview"]).relative_to(base).as_posix())}">'
    page = (f'<!doctype html><html lang="zh"><meta charset="utf-8"><title>RAW 试调</title>'
            '<style>body{background:#141716;color:white;font:16px system-ui;display:flex}'
            'figure{flex:1;margin:1vw}img{width:100%;height:85vh;object-fit:contain}</style>'
            f'<figure>机内 JPG / 内嵌预览{before}</figure>'
            f'<figure>RAW 试调<img src="{escape(tuned.name)}"></figure></html>')
    dest = child(base, "tuned", row["id"] + ".html")
    write_bytes(dest, page.encode("utf-8"))
    return str(dest)


def tune(ws, ids, size=None, infer_size=False, preset=None, reset_style=False,
         overrides=None, **options):
    stats = StageStats("tune")
    base = ws.work("photo")
    rows = catalog(ws)
    root = source_dir(ws)
    session_path = child(base, "session.json")
    session = read_json(session_path, strict=True)
    style = pp3.style_preset(preset)
    edits = read_json(Path(overrides), strict=True) if overrides is not None else {}
    unique_ids(ids)
    if not isinstance(edits, dict) or not edits.keys() <= set(ids):
        raise ValueError("Expected an overrides object keyed by the requested IDs")
    for values in edits.values():
        if (not isinstance(values, dict) or not values.keys() <= pp3.STYLE_KEYS
                or ("lens" in values and not isinstance(values["lens"], bool))):
            raise ValueError("Invalid per-photo style overrides")
        pp3.update(pp3.baseline(style), **values)
    pages, measured, origins = [], {}, {}
    engine = None
    for ident in ids:
        row = rows[ident]
        raw = original(ws, row, root)
        if engine is None:
            engine = engine_info()
        recipe = child(base, "recipes", ident + ".pp3")
        previous_stamp = session.get("drafts", {}).get(ident)
        previous_profile = None
        if previous_stamp and previous_stamp.get("raw") == row["raw_sha256"] and recipe.exists():
            if previous_stamp["recipe"] == digest(recipe):
                previous_profile = pp3.load(recipe)
            elif not reset_style:
                raise ValueError("Draft PP3 was edited externally. Import as --preset or use --reset-style")
        profile = pp3.baseline(style, previous_profile)
        args = {**options, **edits.get(ident, {})}
        framing = session.get("framing", {})
        if ident in framing:
            if framing[ident] is None:
                raise ValueError(f"Crop still pending for {ident}")
            if any(args.get(k) is not None for k in ("angle", "ratio", "crop")) or args.get("original"):
                raise ValueError("Reconfirm framing before changing approved geometry")
            args.update(framing[ident])
        needs_crop = args.get("crop") is not None or args.get("ratio")
        previous = session.get("dimensions", {}).get(ident)
        if size is not None or needs_crop:
            info = dimensions(base, raw, row, engine, override=size, infer=infer_size, stats=stats)
            if info["source"] == "measured":
                measured[ident] = info["size"]
        elif (previous and previous["key"] == size_key(row, engine)
              and session.get("drafts", {}).get(ident, {}).get("raw") == row["raw_sha256"]):
            info = previous
            stats["size_cache_hits"] += 1
        elif profile.getboolean("Crop", "Enabled") and not args.get("original"):
            raise ValueError(f"Reconfirm crop dimensions for {ident}")
        else:
            info = None  # No pixel crop: defer the full-frame probe until export.
        pp3.update(profile, size=info["size"] if info else None, **args)
        preview = child(base, "tuned", ident + ".jpg")
        small = child(base, "tuned", ident + ".pp3")
        profile["Resize"]["Enabled"] = "true"
        pp3.save(profile, small)
        develop(raw, small, preview, "jpg")
        profile["Resize"]["Enabled"] = "false"
        pp3.save(profile, recipe)
        pages.append(compare(base, row, preview))
        if info:
            session.setdefault("dimensions", {})[ident] = info
            origins[ident] = info["source"]
        else:
            session.get("dimensions", {}).pop(ident, None)
        session["final"].pop(ident, None)
        session.get("tone_choices", {}).pop(ident, None)
        session.setdefault("drafts", {})[ident] = {
            "raw": row["raw_sha256"], "recipe": digest(recipe), "preview": digest(preview),
            "engine": semantic_digest(engine),
        }
        save_json(session_path, session)
    drafts = [{"id": k, "raw_sha256": v["raw"], "recipe_sha256": v["recipe"],
               "preview_sha256": v.get("preview"), "engine": v.get("engine"),
               "dimensions": session.get("dimensions", {}).get(k)}
              for k, v in session.get("drafts", {}).items()]
    remember(base, child(base, "draft_check.json"), drafts)
    return {"comparisons": pages, "measured_sizes": measured, "size_sources": origins,
            "stats": stats.finish(base, tuned=len(pages)),
            "drafts_sha256": semantic_digest(drafts), "finalized": False}


def verify(ws, row, stamp, root=None):
    raw = original(ws, row, root)
    recipe = ws.work("photo", "recipes", row["id"] + ".pp3")
    if stamp.get("raw") != row["raw_sha256"] or stamp.get("recipe") != digest(recipe):
        raise ValueError("Draft changed. Tune, review and finalize again")
    if stamp.get("preview"):
        preview = ws.work("photo", "tuned", row["id"] + ".jpg")
        if digest(preview) != stamp["preview"]:
            raise ValueError("Draft changed. Review the new preview")
    return raw, recipe


def finalize(ws, ids):
    path = ws.work("photo", "session.json")
    session = read_json(path)
    rows = catalog(ws)
    root = source_dir(ws)
    for ident in unique_ids(ids):
        stamp = session.get("drafts", {}).get(ident)
        if not stamp:
            raise ValueError("Run tune and review the comparison before finalizing")
        verify(ws, rows[ident], stamp, root)
        session["final"][ident] = stamp
        if ident not in session["selected"]:
            session["selected"].append(ident)
    save_json(path, session)
    return {"finalized": ids}


def export(ws, kind="jpg", dry_run=False, *, name="id", csv=False, zip=False, gallery=False):
    from .verification import export as verified_export
    return verified_export(ws, kind, dry_run, name=name, csv=csv, zip=zip, gallery=gallery)
