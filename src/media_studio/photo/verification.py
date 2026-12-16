"""Verified, resumable publication of photo and PP3 pairs."""
from math import isclose
from pathlib import Path
from dataclasses import dataclass
from shutil import copyfile
from tempfile import NamedTemporaryFile

from . import delivery, pp3
from .stats import StageStats
from .decisions import semantic_digest
from ..common import digest, exif, read_json, save_json, write_bytes
from ..config import child


FORMATS = {"jpg": ["-j95", "-js3"], "tiff": ["-t", "-b16"]}
TAGS = {"Make": 271, "Model": 272, "DateTimeOriginal": 36867, "ISO": 34855,
        "FNumber": 33437, "ExposureTime": 33434, "FocalLength": 37386}


def inspect_image(path, kind, expected, source):
    from PIL import Image

    with Image.open(path) as image:
        required = "JPEG" if kind == "jpg" else "TIFF"
        if image.format != required or list(image.size) != list(expected):
            raise ValueError(f"Unexpected format or dimensions: {image.format} {image.size}, expected {expected}")
        tags = image.getexif()
        if tags.get(274, 1) != 1:
            raise ValueError("Export still has an EXIF rotation")
        if kind == "tiff" and set(image.tag_v2.get(258, ())) != {16}:
            raise ValueError("Expected a 16-bit TIFF")
        sub = tags.get_ifd(34665)
        actual = {k: sub.get(tag, tags.get(tag)) for k, tag in TAGS.items()}
        frac = sub.get(37521, tags.get(37521))
        if frac is not None and actual["DateTimeOriginal"]:
            actual["SubSecDateTimeOriginal"] = f"{actual['DateTimeOriginal']}.{str(frac).strip()}"
        image.load()  # Header-only verification would accept a truncated JPEG.

    keys = [k for k in (*TAGS, "SubSecDateTimeOriginal") if source.get(k) is not None]
    if any(actual.get(k) is None for k in keys):
        actual.update(exif(path))
    checked = {}
    for key in keys:
        value, ref = actual.get(key), source[key]
        if value is None:
            raise ValueError(f"Missing EXIF {key}")
        if key in ("ISO", "FNumber", "ExposureTime", "FocalLength"):
            value = float(value)
            match = isclose(value, float(ref), rel_tol=1e-4)
        else:
            value = str(value).strip()
            match = value == str(ref).strip()
        if not match:
            raise ValueError(f"EXIF mismatch: {key}")
        checked[key] = value
    return checked


def _hash(path):
    return digest(path) if path.is_file() else None


def _pair_hash(target, archive):
    return [_hash(target), _hash(archive)]


def _status(target, archive, previous, key, recipe_hash, pending):
    current = _pair_hash(target, archive)
    if previous and previous.get("verified"):
        hashes = [previous["sha256"], previous["pp3_sha256"]]
        if (previous["key"] == key and hashes == current and hashes[1] == recipe_hash):
            return "skip", current
    else:
        hashes = [None, None]
    # A journal may cover an interrupted pair publication. Never replace an
    # unrelated file, including a manually edited sidecar.
    owned = pending.get("hashes", [None, None])
    for i, value in enumerate(current):
        if value is not None and value not in (hashes[i], owned[i]):
            if i == 1 and value == recipe_hash:
                continue
            return "conflict", current
    if archive.exists() and current[1] != recipe_hash:
        other = target.with_suffix(".tiff" if target.suffix == ".jpg" else ".jpg")
        if other.exists():
            return "conflict", current
    return ("rebuild" if previous or pending else "create"), current


@dataclass
class ExportItem:
    ident: str
    action: str
    raw: Path
    recipe: Path
    target: Path
    archive: Path
    journal: Path
    key: str
    info: dict | None
    before: list
    reusable: tuple[Path, str] | None


def _publish(row, raw, recipe, stamp, target, archive, before, journal,
             key, engine, kind, info, develop, reusable=None):
    profile = pp3.load(recipe)
    if profile.getboolean("Resize", "Enabled"):
        raise ValueError("Full-resolution export requires Resize.Enabled=false")
    if profile.getboolean("Crop", "Enabled"):
        expected = [profile.getint("Crop", k) for k in "WH"]
        for axis, length, full in zip("XY", expected, info["size"]):
            offset = profile.getint("Crop", axis)
            if not 0 <= offset < offset + length <= full:
                raise ValueError("Approved crop falls outside oriented RAW dimensions")
    else:
        expected = info["size"]
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, suffix=target.suffix, delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        if reusable is None:
            develop(raw, recipe, staged, kind)
        else:
            copyfile(reusable[0], staged)
        meta = inspect_image(staged, kind, expected, row["exif"])
        if digest(recipe) != stamp["recipe"] or digest(raw) != stamp["raw"]:
            raise ValueError("Source or PP3 changed during export")
        if _pair_hash(target, archive) != before:
            raise ValueError("Destination changed during export")
        hashes = [digest(staged), stamp["recipe"]]
        if reusable is not None and hashes[0] != reusable[1]:
            raise ValueError("Previously verified image changed during copy")
        entry = {"id": row["id"], "kind": kind, "camera_file": row["raw"],
                 "key": key, "raw_sha256": stamp["raw"], "engine": engine, "flags": FORMATS[kind],
                 kind: target.name, "pp3": archive.name, "bytes": staged.stat().st_size,
                 "sha256": hashes[0], "pp3_sha256": hashes[1],
                 "width": expected[0], "height": expected[1], "size_source": info["source"],
                 "exif": meta, "exif_checked": bool(meta), "verified": True}
        # Publish the verified pair only after validation. A crash after either
        # rename is recoverable without trusting arbitrary files in 03_output.
        save_json(journal, {"hashes": hashes})
        if before[1] != stamp["recipe"]:
            write_bytes(archive, recipe.read_bytes())
        staged.replace(target)
        if _pair_hash(target, archive) != hashes:
            raise ValueError("Published image/PP3 hash mismatch")
        return entry
    finally:
        staged.unlink(missing_ok=True)


def export(ws, kind="jpg", dry_run=False, *, name="id", csv=False, zip=False, gallery=False):
    from .render import develop, dimensions, engine_info, size_key, verify
    from .index import catalog, source_dir

    stats = StageStats("export")
    if kind not in FORMATS:
        raise ValueError("Unknown output format")
    base = ws.work("photo")
    session = read_json(child(base, "session.json"), strict=True)
    rows, root = catalog(ws), source_dir(ws)
    report = child(base, "export_verification.json")
    records = read_json(report, strict=True) if report.exists() else []
    # Keep receipts for earlier naming modes. Switching back must still skip.
    receipts = {(r["id"], r.get("kind", "jpg"), r[r.get("kind", "jpg")]): r for r in records}
    selected = set(session["selected"])
    active = selected.intersection(session["final"], rows)
    names = delivery.filenames(rows, active, name, records)
    existing = delivery.existing_names(ws.output("photo"))
    enabled = [k for k, v in (("csv", csv), ("zip", zip), ("gallery", gallery)) if v]
    paths, owned = delivery.check_artifacts(ws, enabled, existing)
    plan, invalid = [], {}
    engine = None
    for ident, stamp in session["final"].items():
        if ident not in selected:
            continue
        try:
            row = rows[ident]
            raw, recipe = verify(ws, row, stamp, root)
            if session.get("drafts", {}).get(ident) != stamp:
                raise ValueError("Draft changed. Review again")
        except (KeyError, ValueError, OSError) as exc:
            invalid[ident] = str(exc)
            continue
        if engine is None:
            engine = engine_info()
        info = session.get("dimensions", {}).get(ident)
        if info and info["key"] != size_key(row, engine):
            info = None
        key = semantic_digest({"raw": stamp["raw"], "recipe": stamp["recipe"], "engine": engine,
                               "kind": kind, "flags": FORMATS[kind], "validation": 1})
        target = ws.output("photo", names[ident] + "." + kind)
        archive = ws.output("photo", names[ident] + ".pp3")
        journal = child(base, "publishing", target.name + ".json")
        pending = read_json(journal, strict=True) if journal.exists() else {}
        prior = receipts.get((ident, kind, target.name))
        action, before = _status(target, archive, prior, key, stamp["recipe"], pending)
        for dest in (target, archive):
            if dest.is_dir() or existing.get(delivery.folded(dest.name), dest.name) != dest.name:
                action = "conflict"
        reusable = None
        if action == "create":
            for r in records:
                if (r["id"] == ident and r.get("kind") == kind and r.get("verified")
                        and r["key"] == key and r["pp3_sha256"] == stamp["recipe"]):
                    candidate = ws.output("photo", r[kind])
                    if _pair_hash(candidate, ws.output("photo", r["pp3"])) == [r["sha256"], stamp["recipe"]]:
                        reusable = (candidate, r["sha256"])
                        action = "copy"
                        break
        plan.append(ExportItem(ident, action, raw, recipe, target, archive, journal, key,
                               info, before, reusable))

    if invalid and not dry_run:
        for ident in invalid:
            session["final"].pop(ident)
        save_json(child(base, "session.json"), session)
        if not plan:
            raise ValueError(next(iter(invalid.values())))
    result = {"dry_run": dry_run, "outputs": [str(p.target) for p in plan],
              "archives": [str(p.archive) for p in plan],
              "actions": {p.ident: p.action for p in plan}, "invalid": invalid,
              "skipped": [p.ident for p in plan if p.action == "skip"], "written": [],
              "report": str(report), "artifacts": {k: str(v) for k, v in paths.items()}}
    counts = {"planned": len(plan), "skipped": len(result["skipped"]), "written": 0, "copied": 0}
    if dry_run:
        result["stats"] = stats.finish(base, persist=False, **counts)
        return result
    conflicts = [p.ident for p in plan if p.action == "conflict"]
    if conflicts:
        raise ValueError(f"Output conflict. Preserve or move modified files before retry: {conflicts}")
    entries = []
    for p in plan:
        address = (p.ident, kind, p.target.name)
        if p.action == "skip":
            entries.append(receipts[address])
            continue
        row = rows[p.ident]
        info = p.info
        if not info:
            info = dimensions(base, p.raw, row, engine, stats=stats)
        else:
            stats["size_cache_hits"] += 1
        entry = _publish(row, p.raw, p.recipe, session["final"][p.ident], p.target, p.archive,
                         p.before, p.journal, p.key, engine, kind, info, develop, p.reusable)
        entry["name_mode"] = name
        receipts[address] = entry
        entries.append(entry)
        save_json(report, list(receipts.values()))
        p.journal.unlink(missing_ok=True)
        result["written"].append(p.ident)
        counts["written"] += 1
        counts["copied"] += int(p.reusable is not None)
    if entries:
        delivery.publish(ws, entries, paths, owned)
        result["artifact_sha256"] = {k: owned[path.name] for k, path in paths.items()}
    else:
        result["artifacts"] = {}
    result["stats"] = stats.finish(base, **counts)
    if entries:
        stage_stats = read_json(child(base, "photo_stats.json"), strict=True)
        for entry in entries:
            entry["stats"] = result["stats"]
            entry["stage_stats"] = stage_stats
        save_json(report, list(receipts.values()))
    return result
