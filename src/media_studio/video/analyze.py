import math
import os
import tempfile
from pathlib import Path
import re
from importlib.util import find_spec

from ..common import read_json, run, save_json, write_bytes
from ..config import child


def silences(log, duration):
    ranges, start = [], None
    for kind, value in re.findall(r"silence_(start|end):\s*(-?[\d.]+)", log):
        if kind == "start":
            start = max(0, float(value))
        elif start is not None:
            ranges.append([start, min(duration, float(value))])
            start = None
    if start is not None:
        ranges.append([start, duration])
    return ranges


def srt_time(seconds):
    secs, ms = divmod(round(seconds * 1000), 1000)
    minutes, secs = divmod(secs, 60)
    return f"{minutes // 60:02}:{minutes % 60:02}:{secs:02},{ms:03}"


def load_model(name, warnings):
    if not name:
        return None
    if find_spec("faster_whisper") is None:
        warnings.append("faster-whisper unavailable. Skipped subtitle draft.")
        return None
    try:
        from faster_whisper import WhisperModel
        return WhisperModel(name, device="cpu", compute_type="int8", local_files_only=True)
    except Exception as exc:  # Optional backends can fail to load native libraries.
        warnings.append(f"Local speech model unavailable: {exc}")
        return None


def windows_font_filter():
    if os.name != "nt":
        return "", None
    roots = [Path(os.environ["WINDIR"]) / "Fonts"] if os.environ.get("WINDIR") else []
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Windows" / "Fonts")
    candidates = ("arial.ttf", "segoeui.ttf", "consola.ttf", "tahoma.ttf", "msyh.ttc", "simhei.ttf")
    for root in roots:
        for name in candidates:
            path = root / name
            if path.is_file():
                escaped = path.as_posix().replace(":", r"\:")
                return f"fontfile='{escaped}':", None
    if os.environ.get("FONTCONFIG_FILE") and Path(os.environ["FONTCONFIG_FILE"]).is_file():
        return "", None
    return None, "Skipped contact sheet timestamp overlay: no Windows font found for drawtext."


def sheet_step(duration):
    """Sample short clips densely, up to one frame every five seconds."""
    return min(5, max(1, math.ceil(duration / 120)) / 2)


def contact_sheets(args, video, count, step, sheet, font):
    # Match the decoded frame count from the passthrough proxy. In particular
    # duration * nominal_fps is not the index of the last VFR frame.
    overlay = (
        f"drawtext={font}" + r"text='%{pts\:hms}':fontsize=17:fontcolor=white:box=1:boxcolor=black@0.7:"
        "x=6:y=h-th-6,"
    ) if font is not None else ""
    filters = (f"setpts=PTS-STARTPTS,select='eq(n,0)+eq(n,{count-1})+"
               f"gt(floor(t/{step}),floor(prev_t/{step}))',showinfo@sample,"
               "scale=320:200:force_original_aspect_ratio=decrease:reset_sar=1,"
               "pad=320:200:(ow-iw)/2:(oh-ih)/2,"
               f"{overlay}tile=5x4:padding=2")
    with tempfile.TemporaryDirectory(dir=sheet.parent) as tmp:
        pattern = Path(tmp) / "%04d.jpg"
        result = run("ffmpeg", *args, "-map", video, "-vf", filters,
                     "-fps_mode", "passthrough", "-q:v", "2", pattern,
                     "-map", video, "-vf",
                     "setpts=PTS-STARTPTS,scale=320:-2,select='gt(scene,0.35)',showinfo@scene",
                     "-an", "-f", "null", "-")
        log = result.stderr.decode("utf-8", "replace")

        def stamps(label):
            return [float(t) for t in re.findall(
                rf"showinfo@{label}\b[^\n]*?pts_time:\s*([0-9.eE+-]+)", log)]

        times = stamps("sample")
        if not times:
            raise RuntimeError("Missing contact sheet timestamps")
        pages = []
        for index in range(0, len(times), 20):
            page = index // 20 + 1
            target = sheet if page == 1 else child(sheet.parent, f"{sheet.stem}_{page:04d}.jpg")
            (Path(tmp) / f"{page:04d}.jpg").replace(target)
            pts = times[index:index + 20]
            pages.append({"file": target.name, "start": pts[0], "end": pts[-1], "timestamps": pts})
        return pages, stamps("scene")


def inspect_clip(source, clip, proxy, sheet):
    duration = clip["duration"]
    if duration <= 0:
        raise ValueError(f"No usable duration: {source.name}")
    video = f"0:{clip['video_index']}"
    args = ["-hide_banner", "-nostdin", "-y", "-i", source]
    audio = ["-af", "silencedetect=n=-35dB:d=0.4", "-c:a", "aac", "-b:a", "96k"] if clip["audio"] else []
    result = run("ffmpeg", *args, "-progress", "pipe:1", "-map", video, "-map", "0:a:0?", "-vf",
                 "scale=w='min(1280,iw)':h='min(720,ih)':force_original_aspect_ratio=decrease:"
                 "force_divisible_by=2:reset_sar=1,format=yuv420p", "-fps_mode", "passthrough",
                 "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", "28", *audio, proxy)
    log = result.stderr.decode("utf-8", "replace")
    counts = re.findall(rb"(?m)^frame=\s*(\d+)", result.stdout)
    if not counts or int(counts[-1]) <= 0:
        raise RuntimeError(f"Could not count decoded frames for {source.name}")
    font, font_warning = windows_font_filter()
    step = sheet_step(duration)
    pages, scenes = contact_sheets(args, video, int(counts[-1]), step, sheet, font)
    if not sheet.is_file() or not proxy.is_file():
        raise RuntimeError(f"Could not build previews for {source.name}")
    info = {"silences": silences(log, duration), "scenes": scenes, "sheets": pages, "step": step}
    if font_warning:
        info["warnings"] = [font_warning]
    return info


def analyze(ws, model="base"):
    base = ws.work("video")
    clips = read_json(child(base, "manifest.json"))["clips"]
    if not clips:
        raise ValueError("Ingest videos before analysis")
    warnings, segments, entries, sheets = [], [], [], []
    speech = load_model(model, warnings)
    offset = 0.0
    analysis = child(base, "analysis")
    analysis.mkdir(exist_ok=True)
    for clip in clips:
        ident = clip["id"]
        src = child(base, "clips", clip["file"])
        proxy = child(analysis, f"{ident}.mp4")
        sheet = child(analysis, f"{ident}.jpg")
        hints = inspect_clip(src, clip, proxy, sheet)
        sheets.extend({"id": ident, "step": hints["step"], **page} for page in hints.get("sheets", []))
        warnings.extend(hints.pop("warnings", []))
        if speech and clip["audio"]:
            try:
                lines, _ = speech.transcribe(str(proxy), word_timestamps=True)
                for line in lines:
                    start, end = srt_time(offset + line.start), srt_time(offset + line.end)
                    segments.append(f"{len(segments)+1}\n{start} --> {end}\n{line.text.strip()}\n\n")
            except Exception as exc:
                warnings.append(f"Transcription {ident}: {exc}")
        entries.append({"id": ident, "keep_ranges": [[0, clip["duration"]]], "cut_ranges": [],
                        "analysis": {**hints, "proxy": proxy.relative_to(base).as_posix(),
                                     "sheet": sheet.relative_to(base).as_posix()}})
        offset += clip["duration"]
    draft = {"mode": "auto", "clips": entries, "transition": {"type": "cut", "duration": 0},
             "subtitles": {"file": "draft.srt" if segments else None,
                           "mode": "external" if segments else "none"}}
    edl = child(base, "edl.json")
    if edl.exists():
        edl = child(base, "edl.proposed.json")
        warnings.append("Kept existing edl.json. Review the proposed EDL separately.")
        if segments:
            draft["subtitles"]["file"] = "draft.proposed.srt"
    if segments:
        write_bytes(child(base, draft["subtitles"]["file"]), "".join(segments).encode("utf-8"))
    index = child(analysis, "sheets.json")
    save_json(index, {"columns": 5, "rows": 4, "sheets": sheets})
    save_json(edl, draft)
    return {"edl": str(edl), "clips": len(entries), "sheets": str(index), "warnings": warnings}
