from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import os
import sys

from .. import common as _common
from .stats import StageStats
from ..common import digest, exif, exif_batch, find_tool, read_json, run, save_json, timestamp, write_bytes
from ..config import child

RAW = {".arw", ".cr2", ".cr3", ".nef", ".raf", ".orf", ".rw2", ".dng", ".pef"}
JPG = {".jpg", ".jpeg"}


def jpg_exif(path):
    try:
        from PIL import Image
        with Image.open(path) as image:
            data = image.getexif()
            nested = data.get_ifd(34665)
            tags = {"DateTimeOriginal": 36867, "Model": 272, "Orientation": 274, "Make": 271,
                    "FocalLength": 37386, "FNumber": 33437, "ExposureTime": 33434, "ISO": 34855}
            result = {"ImageWidth": image.width, "ImageHeight": image.height}
            for name, key in tags.items():
                value = nested.get(key, data.get(key))
                if value is not None:
                    result[name] = value if isinstance(value, (int, str)) else float(value)
            return result
    except (ImportError, OSError, ValueError, TypeError, ZeroDivisionError):
        return {}


def pairs(items):
    """Pair only unique matches. Never guess between frames sharing a timestamp."""
    remaining = set(items)
    for by_time in (False, True):
        buckets = defaultdict(lambda: ([], []))
        for path in sorted(remaining):
            key = items[path]["time"] if by_time else path.stem.casefold()
            if key:
                buckets[path.parent, key][int(path.suffix.lower() in JPG)].append(path)
        for raws, jpgs in buckets.values():
            if len(raws) == len(jpgs) == 1:
                remaining.difference_update([raws[0], jpgs[0]])
                yield raws[0], jpgs[0]
    for path in sorted(remaining):
        yield (path, None) if path.suffix.lower() in RAW else (None, path)


def embedded(raw):
    if not find_tool("exiftool"):
        return None
    for tag in ("JpgFromRaw", "PreviewImage", "ThumbnailImage"):
        result = run("exiftool", "-b", "-" + tag, raw)
        if result.stdout:
            return result.stdout
    return None


def metrics(gray):
    try:
        import cv2
        import numpy as np
        values = np.asarray(gray)
        sharpness = cv2.Laplacian(values, cv2.CV_64F).var()
        histogram = np.bincount(values.ravel(), minlength=256)
        count = values.size
    except (ImportError, OSError):
        from PIL import ImageFilter, ImageStat
        # Offset signed responses around mid-gray for Pillow's 8-bit convolution.
        kernel = ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=8, offset=128)
        filtered = gray.filter(kernel)
        if min(gray.size) > 2:
            filtered = filtered.crop((1, 1, gray.width - 1, gray.height - 1))
        sharpness = ImageStat.Stat(filtered).var[0] * 64
        histogram = gray.histogram()
        count = gray.width * gray.height
    return {"sharpness": round(float(sharpness), 2),
            "highlights": round(float(sum(histogram[250:])) / count, 5),
            "blacks": round(float(sum(histogram[:6])) / count, 5)}


def make_preview(data, destination):
    try:
        from PIL import Image, ImageOps
    except ImportError:
        try:
            import cv2
            import numpy as np
        except ImportError as exc:
            raise RuntimeError("Install Pillow or opencv-python for previews") from exc
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("Unreadable JPEG")
        ratio = min(1, 1280 / max(image.shape[:2]))
        image = cv2.resize(image, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)
        write_bytes(destination, cv2.imencode(".jpg", image)[1].tobytes())
        return metrics(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
    with Image.open(BytesIO(data)) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
        image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        image.save(buffer, "JPEG", quality=90)
        write_bytes(destination, buffer.getvalue())
        return metrics(image.convert("L"))


def recommend(scores):
    if not scores:
        return "candidate", ["缺少预览，需人工核验"]
    reasons = []
    if scores["sharpness"] < 35:
        reasons.append("清晰度偏低")
    if scores["highlights"] > 0.05:
        reasons.append("高光溢出")
    if scores["blacks"] > 0.1:
        reasons.append("暗部堵塞")
    if not reasons:
        return "keep", ["未触发清晰度或曝光告警"]
    return ("reject" if len(reasons) > 1 else "candidate"), reasons


def burst_groups(rows, seconds=2):
    last, previous, group = None, None, 0
    for row in rows:
        now = timestamp(row["taken"])
        camera = row["exif"].get("Model")
        if not last or not now or (now - last).total_seconds() > seconds or camera != previous:
            group += 1
        row["burst_group_id"] = group
        last, previous = now, camera


def _photo_source(ws, source):
    source_dir = ws.source_root(source)
    if source is not None and (source_dir == ws.root or source_dir in ws.root.parents
                               or ws.root in source_dir.parents):
        raise ValueError("External photo source and workspace must be separate. Use the default for inbox.")
    return source_dir


def index(ws, source=None):
    stats = StageStats("index")
    source_dir = _photo_source(ws, source)
    source_label = str(source_dir) if source is not None else None
    base = ws.work("photo")
    items, warnings, rows = {}, [], []
    sources = list(ws.sources(RAW | JPG, source))
    has_exiftool = bool(find_tool("exiftool"))
    if not has_exiftool:
        warnings.append("No exiftool. Limited EXIF and no RAW embedded preview extraction.")
    if exif is not _common.exif:
        batch_meta, batch_errors = {}, {}
        for path in sources:
            try:
                batch_meta[path] = exif(path)
            except (RuntimeError, ValueError) as exc:
                batch_errors[path] = str(exc)
                batch_meta[path] = {}
    elif has_exiftool:
        batch_meta, batch_errors = exif_batch(sources)
    else:
        batch_meta, batch_errors = {path: {} for path in sources}, {}

    for path in sources:
        if path in batch_errors:
            warnings.append(batch_errors[path])
        meta = dict(batch_meta.get(path, {}))
        meta.pop("SourceFile", None)
        if path.suffix.lower() in JPG and not meta.get("DateTimeOriginal"):
            meta = {**jpg_exif(path), **meta}
        taken = timestamp(meta.get("SubSecDateTimeOriginal"), meta.get("DateTimeOriginal"),
                          meta.get("CreateDate"))
        items[path] = {"exif": meta, "time": taken.isoformat() if taken else None}

    pair_list = list(pairs(items))
    if pair_list:
        child(base, "previews").mkdir(parents=True, exist_ok=True)

    def build_row(pair):
        raw, jpg = pair
        raw_path = raw.relative_to(source_dir).as_posix() if raw else None
        jpg_path = jpg.relative_to(source_dir).as_posix() if jpg else None
        ident = sha256((raw_path or jpg_path).encode("utf-8")).hexdigest()[:16]
        raw_meta = items[raw]["exif"] if raw else {}
        meta = {**(items[jpg]["exif"] if jpg else {}), **raw_meta}
        width = raw_meta.get("ImageWidth") or raw_meta.get("ExifImageWidth")
        height = raw_meta.get("ImageHeight") or raw_meta.get("ExifImageHeight")
        if meta.get("Orientation") in (5, 6, 7, 8):
            width, height = height, width
        scores, preview, local_warnings = {}, None, []
        dest = child(base, "previews", ident + ".jpg")
        for media in filter(None, [jpg, raw]):
            try:
                data = media.read_bytes() if media == jpg else embedded(raw)
                if data:
                    scores = make_preview(data, dest)
                    preview = dest.relative_to(base).as_posix()
                    break
            except (OSError, ValueError, RuntimeError, ImportError) as exc:
                local_warnings.append(f"{media.name}: {exc}")
        tag, reasons = recommend(scores)
        row = {"id": ident, "raw": raw_path, "jpg": jpg_path,
               "raw_sha256": digest(raw) if raw else None,
               "status": "paired" if raw and jpg else "raw_only" if raw else "jpg_only",
               "taken": items[raw or jpg]["time"] or items[jpg or raw]["time"],
               "exif": meta, "raw_size": [width, height] if width and height else None,
               "preview": preview, "quality": scores, "recommendation": tag,
               "reasons": reasons}
        return row, local_warnings

    total = len(pair_list)
    if total > 8:
        workers = min(4, os.cpu_count() or 2)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for done, (row, local_warnings) in enumerate(pool.map(build_row, pair_list), 1):
                rows.append(row)
                warnings.extend(local_warnings)
                if total >= 50 and (done % 100 == 0 or done == total):
                    print(f"Indexed {done}/{total} photos...", file=sys.stderr)
    else:
        for pair in pair_list:
            row, local_warnings = build_row(pair)
            rows.append(row)
            warnings.extend(local_warnings)
    rows.sort(key=lambda r: (r["taken"] or "~", r["raw"] or r["jpg"]))
    burst_groups(rows)
    path = child(base, "photo_index.json")
    previous_source = read_json(path).get("source_root") if path.is_file() else None
    source_changed = path.is_file() and previous_source != source_label
    save_json(path, {"source_root": source_label, "photos": rows})
    session = child(base, "session.json")
    if not session.exists() or source_changed:
        if source_changed and session.exists():
            warnings.append("Source directory changed. Reset photo session.")
        save_json(session, {"selected": [], "final": {}})
    return {"index": str(path), "source": str(source_dir), "count": len(rows), "warnings": warnings,
            "stats": stats.finish(base, indexed=len(rows))}


def source_dir(ws):
    configured = read_json(ws.work("photo", "photo_index.json")).get("source_root")
    return _photo_source(ws, configured)


def catalog(ws):
    rows = read_json(ws.work("photo", "photo_index.json"))["photos"]
    return {row["id"]: row for row in rows}
