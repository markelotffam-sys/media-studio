from datetime import datetime
from fractions import Fraction
import json
import re
import shutil
import tempfile
from pathlib import Path

from ..common import digest, exif, read_json, run, save_json, timestamp
from ..config import child

EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".mxf", ".m2ts", ".webm", ".3gp"}


def probe(path):
    result = run("ffprobe", "-v", "error", "-show_streams", "-show_format",
                 "-show_data_hash", "sha256", "-of", "json", path)
    data = json.loads(result.stdout)
    streams = data["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ValueError(f"No video stream: {path.name}")
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    container = data.get("format", {})
    tags = {k.lower(): v for s in (video, container) for k, v in s.get("tags", {}).items()}
    fps = video.get("avg_frame_rate", "0/0")
    nominal = video.get("r_frame_rate", "0/0")
    if fps in ("0/0", "0/1"):
        fps = nominal
    try:
        vfr = Fraction(fps) != Fraction(nominal)
    except (ValueError, ZeroDivisionError):
        vfr = None
    rotation = next((s["rotation"] for s in video.get("side_data_list", []) if "rotation" in s),
                    tags.get("rotate", 0))
    fields = ("codec_name", "profile", "level", "width", "height", "pix_fmt", "color_space",
              "color_range", "color_transfer", "color_primaries", "time_base", "field_order",
              "sample_aspect_ratio", "extradata_hash")
    return {
        "duration": float(video.get("duration") or container.get("duration") or 0),
        "video_index": video.get("index", 0),
        "video": {**{k: video.get(k) for k in fields}, "fps": fps, "nominal_fps": nominal,
                  "vfr": vfr, "rotation": int(rotation)},
        "audio": {k: audio.get(k) for k in ("codec_name", "sample_rate", "channels", "channel_layout",
                                             "profile", "time_base", "extradata_hash")} if audio else None,
        "tags": tags,
    }


def device_tag(model):
    model = str(model or "")
    if "iphone" in model.lower():
        return "iPhone"
    if re.search("glasses|ray.ban|spectacles", model, re.I):
        return "Glasses"
    if re.search(r"sony|ilce|canon|nikon|fujifilm|panasonic|gopro|insta360|dji|lumix|leica|osmo", model, re.I):
        return re.sub("[^a-zA-Z0-9]+", "", model)[:32]
    return "Camera"


def capture_time(source, meta, tags):
    raw = tags.get("creation_time")
    match = re.search(r"(?<!\d)(\d{8})[-_T ]?(\d{6})(?!\d)", source.stem)
    filename = None
    if match:
        try:
            filename = datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S").isoformat()
        except ValueError:
            pass
    # QuickTime CreateDate from ExifTool can be the UTC clock with its offset
    # removed. Prefer the explicitly zoned container tag over that duplicate.
    for key, value in (("DateTimeOriginal", meta.get("DateTimeOriginal")),
                       ("com.apple.quicktime.creationdate", tags.get("com.apple.quicktime.creationdate")),
                       ("creation_time", raw), ("CreateDate", meta.get("CreateDate")),
                       ("filename", filename)):
        taken = timestamp(value)
        if taken is not None:
            break
    else:
        key, taken = "mtime", datetime.fromtimestamp(source.stat().st_mtime)
    return taken, {"creation_time_raw": raw, "filename_time": filename,
                   "taken_local": taken.isoformat(), "time_source": key}


def ingest(ws, dry_run=False, device=None, source=None):
    if device is not None and not re.fullmatch(r"[a-zA-Z0-9_]{1,32}", device):
        raise ValueError("Expected --device with 1–32 letters (ASCII), digits or underscores")
    source_dir = ws.source_root(source)
    manifest = ws.work("video", "manifest.json")
    clips = ws.work("video", "clips")
    records = read_json(manifest)["clips"] if manifest.exists() else []
    known = {r["sha256"]: r for r in records}
    used = {r["file"].lower() for r in records}
    added, duplicates, warnings = [], [], []
    for source_file in ws.sources(EXTENSIONS, source):
        sha = digest(source_file)
        original = source_file.relative_to(source_dir).as_posix()
        if sha in known and (sha in added or child(clips, known[sha]["file"]).is_file()):
            duplicates.append({"source": original, "id": known[sha]["id"]})
            continue
        if sha in known:
            record = known[sha]
        else:
            info = probe(source_file)
            tags = info.pop("tags")
            try:
                meta = exif(source_file)
            except (RuntimeError, ValueError) as exc:
                meta = {}
                warnings.append(str(exc))
            taken, timing = capture_time(source_file, meta, tags)
            label = device or device_tag(meta.get("Model") or tags.get("com.apple.quicktime.model")
                                         or tags.get("model") or meta.get("Make"))
            base = f"{taken:%Y%m%d_%H%M%S}_{label}"
            seq = 1
            while True:
                name = f"{base}_{seq:03}{source_file.suffix.lower()}"
                if name.lower() not in used and not child(clips, name).exists():
                    break
                seq += 1
            used.add(name.lower())
            record = {"id": sha[:16], "source": original, "file": name, "sha256": sha,
                      "taken": taken.isoformat(), "device": label, **timing, **info}
            known[sha] = record
            records.append(record)
        if not dry_run:
            clips.mkdir(parents=True, exist_ok=True)
            target = child(clips, record["file"])
            with tempfile.TemporaryDirectory(dir=clips) as tmp:
                staged = Path(tmp) / "clip"
                shutil.copy2(source_file, staged)
                if digest(staged) != sha:
                    raise ValueError(f"Source changed during copy: {original}")
                staged.replace(target)
        added.append(sha)
    records.sort(key=lambda r: (r["taken"], r["file"]))
    if not dry_run:
        save_json(manifest, {"clips": records})
    return {"dry_run": dry_run, "copies": [{"source": known[k]["source"], "file": known[k]["file"]}
                                          for k in added],
            "duplicates": duplicates, "warnings": warnings, "manifest": str(manifest)}
