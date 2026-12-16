from fractions import Fraction
import json
from pathlib import Path
import re
import tempfile

from ..common import digest, read_json, run, save_json, write_bytes
from ..config import child
from .ingest import probe
from .privacy import RATE, blur_graph, check_privacy, mute_filter, number
from .timing import fade_seconds, frame_plan, join_durations, output_format


def ranges(entry, duration):
    def validate(items):
        if not isinstance(items, list):
            raise ValueError("Expected ranges array")
        last = 0
        for a, b in items:
            if not (number(a) and number(b) and 0 <= last <= a < b <= duration):
                raise ValueError("Ranges must be ordered, disjoint and within the clip")
            last = b
            yield a, b

    kept = list(validate(entry.get("keep_ranges", [[0, duration]])))
    for start, end in validate(entry.get("cut_ranges", [])):
        remaining = []
        for a, b in kept:
            if a < start:
                remaining.append((a, min(b, start)))
            if end < b:
                remaining.append((max(a, end), b))
        kept = remaining
    return kept


def validate_edit(edl):
    """Fail on misspelled instructions instead of silently rendering unwanted frames."""
    def fields(item, names):
        if not isinstance(item, dict) or set(item) - set(names):
            raise ValueError(f"Invalid edit fields. Allowed: {', '.join(names)}")

    def check_hints(value):
        if isinstance(value, dict):
            for key, nested in value.items():
                if re.search("blur|mask|mute|filter|privacy|redact|mosaic|censor|pixelate|obscure", key, re.I):
                    raise ValueError(f"Unsupported analysis field {key}. Put privacy fields on each clip")
                check_hints(nested)
        elif isinstance(value, list):
            for nested in value:
                check_hints(nested)

    fields(edl, ("clips", "mode", "transition", "transitions", "edges", "subtitles", "target"))
    if not isinstance(edl.get("clips"), list) or not edl["clips"]:
        raise ValueError("Expected nonempty clips array")
    if edl.get("mode", "auto") not in ("auto", "lossless", "normalized"):
        raise ValueError("Invalid edit mode")
    for clip in edl["clips"]:
        fields(clip, ("id", "keep_ranges", "cut_ranges", "analysis", "blur_regions", "mute_ranges"))
        if not isinstance(clip.get("id"), str):
            raise ValueError("Each clip requires a string id")
        check_privacy(clip)
        analysis = clip.get("analysis", {})
        if not isinstance(analysis, dict):
            raise ValueError("Invalid analysis object")
        check_hints(analysis)
    fade_seconds(edl.get("transition", {}), legacy=True)
    if not isinstance(edl.get("transitions", []), list):
        raise ValueError("Expected transitions array")
    for transition in edl.get("transitions", []):
        if not isinstance(transition, dict) or "type" not in transition:
            raise ValueError("Each transition requires a type")
        fade_seconds(transition)
    edges = edl.get("edges", {})
    fields(edges, ("intro", "outro"))
    if any(not number(t) or t < 0 for t in edges.values()):
        raise ValueError("Expected nonnegative intro/outro seconds")
    fields(edl.get("subtitles", {}), ("mode", "file"))
    fields(edl.get("target", {}), ("width", "height", "fps", "codec"))
    if edl.get("target", {}).get("codec", "h264") not in ("h264", "h265", "prores"):
        raise ValueError("Expected h264, h265 or prores")


def timeline(base, edl):
    records = {c["id"]: c for c in read_json(child(base, "manifest.json"))["clips"]}
    verified, parts = {}, []
    for entry in edl["clips"]:
        clip = records[entry["id"]]
        if not re.fullmatch(r"[A-Za-z0-9_]+\.[A-Za-z0-9]+", clip["file"]):
            raise ValueError("Invalid normalized clip filename")
        source = child(base, "clips", clip["file"])
        if source not in verified:
            if digest(source) != clip["sha256"]:
                raise ValueError(f"Changed clip: {source.name}")
            verified[source] = probe(source)
        info = verified[source]
        check_privacy(entry, info["duration"])
        for start, end in ranges(entry, info["duration"]):
            parts.append((source, {**info, "edit": entry}, start, end))
    if not parts:
        raise ValueError("Empty edit")
    return parts


def copy_compatible(parts):
    first = parts[0][1]
    return all(all(info[key] == first[key] for key in ("video", "audio", "video_index"))
               for _, info, _, _ in parts)


def copy_command(parts, base, listing):
    lines = ["ffconcat version 1.0"]
    for path, _, start, end in parts:
        lines.extend([f"file {path.relative_to(base).as_posix()}", f"inpoint {start:.9f}",
                      f"outpoint {end:.9f}"])
    write_bytes(listing, ("\n".join(lines) + "\n").encode("ascii"))
    return ["-f", "concat", "-safe", "1", "-i", listing,
            "-map", f"0:{parts[0][1]['video_index']}", "-map", "0:a:0?", "-c", "copy"]


def color_filter(video):
    transfer = video["color_transfer"]
    if transfer in ("smpte2084", "arib-std-b67"):
        return (f"zscale=pin=bt2020:tin={transfer}:min=bt2020nc:t=linear:npl=100,"
                "format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=mobius:desat=2,"
                "zscale=t=bt709:m=bt709:r=limited,")
    if video["color_space"] in ("smpte170m", "bt470bg", "bt2020nc"):
        return "scale=in_color_matrix=auto:out_color_matrix=bt709:out_range=tv,"
    return ""


def normalized(parts, fade, burn, target, *, scratch=None, edl=None, preview=False):
    """The CLI always supplies scratch for external graphs. Keep the legacy builder API."""
    width, height, fps = output_format(parts, target)
    joins = join_durations(edl, len(parts)) if edl is not None else [fade] * (len(parts) - 1)
    plan = frame_plan(parts, fps, joins, (edl or {}).get("edges", {}))
    codec = target.get("codec", "h264")
    encoders = {"h264": ["-c:v", "libx264", "-crf", "15", "-preset", "slow"],
                "h265": ["-c:v", "libx265", "-crf", "15", "-preset", "slow"],
                "prores": ["-c:v", "prores_ks", "-profile:v", "3"]}
    if codec not in encoders:
        raise ValueError("Expected h264, h265 or prores")
    if preview:
        encoders["h264"] = ["-c:v", "libx264", "-crf", "25", "-preset", "veryfast"]
    pix = {"h264": "yuv420p", "h265": "yuv420p10le", "prores": "yuv422p10le"}[codec]
    args, graph = [], []
    video, audio = "v0", "a0"
    vclock = f"settb={fps.denominator}/{fps.numerator},setpts=N"
    aclock = f"asettb=1/{RATE},asetpts=N"
    for i, (source, info, start, end) in enumerate(parts):
        spec = plan["segments"][i]
        frames, samples = spec["frames"], spec["samples"]
        entry = info.get("edit", {})
        # Keep repeated input names short on Windows, including in deep workspaces.
        if scratch is not None and source.parent.parent == scratch.parent:
            source = Path("..") / source.parent.name / source.name
        args += ["-ss", f"{start:.9f}", "-t", f"{end - start:.9f}", "-i", source]
        stream = info["video_index"]
        graph.append(
            f"[{i}:{stream}]{color_filter(info['video'])}"
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2:reset_sar=1,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
            f"setsar=1,fps=fps={fps}:start_time=0:round=near,tpad=stop_mode=clone:stop=-1,"
            f"trim=end_frame={frames},format={pix},{vclock},"
            f"setparams=colorspace=bt709:color_trc=bt709:color_primaries=bt709[scaled{i}]")
        graph.extend(blur_graph(i, entry, start, end, frames, fps, width, height, pix, scratch))
        sound = (f"[{i}:a:0]aresample={RATE}:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,apad"
                 if info["audio"] else f"anullsrc=r={RATE}:cl=stereo")
        mute = mute_filter(entry.get("mute_ranges", []), start, end)
        graph.append(f"{sound},atrim=end_sample={samples},{aclock}{mute},"
                     f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
        if i:
            overlap = spec["overlap"]
            if overlap:
                offset = float(spec["start_frame"] / fps)
                vjoin = f"xfade=transition=fade:duration={float(overlap/fps):.9f}:offset={offset:.9f}"
                ajoin = f"acrossfade=ns={spec['overlap_samples']}:c1=tri:c2=tri"
            else:
                vjoin, ajoin = "concat=n=2:v=1:a=0", "concat=n=2:v=0:a=1"
            graph.extend([f"[{video}][v{i}]{vjoin},{vclock}[outv{i}]",
                          f"[{audio}][a{i}]{ajoin},{aclock}[outa{i}]"])
            video, audio = f"outv{i}", f"outa{i}"
    if burn:
        graph.append(f"[{video}]subtitles={burn.name}[subbed]")
        video = "subbed"
    for edge, direction in (("intro", "in"), ("outro", "out")):
        length = plan[f"{edge}_frames"]
        if not length:
            continue
        samples = plan[f"{edge}_samples"]
        # Fade all the way to black on the last encoded frame.
        n = length if direction == "in" else max(1, length - 1)
        start = 0 if direction == "in" else max(0, plan["video_frames"] - 1 - n)
        first = 0 if direction == "in" else plan["audio_samples"] - samples
        graph.extend([f"[{video}]fade=t={direction}:s={start}:n={n}[v{edge}]",
                      f"[{audio}]afade=t={direction}:ss={first}:ns={samples}[a{edge}]"])
        video, audio = f"v{edge}", f"a{edge}"
    sound_codec = ["-c:a", "pcm_s16le"] if codec == "prores" else ["-c:a", "aac", "-b:a", "256k"]
    script = ";\n".join(graph) + "\n"
    if scratch is not None:
        (scratch / "edit.ffgraph").write_text(script, encoding="ascii")
        args += ["-/filter_complex", "edit.ffgraph"]
    else:
        args += ["-filter_complex", script]
    args += ["-map", f"[{video}]", "-map", f"[{audio}]", "-map_metadata", "-1", "-map_chapters", "-1",
             *encoders[codec], "-pix_fmt", pix, "-r", str(fps), "-fps_mode", "cfr",
             "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709",
             *sound_codec, "-ar", str(RATE), "-ac", "2"]
    return args, {**plan, "width": width, "height": height, "filter_graph": script,
                  "codec_name": "hevc" if codec == "h265" else codec}


def stream_timing(path):
    data = run("ffprobe", "-v", "error", "-show_entries",
               "stream=codec_type,duration,start_time,nb_frames", "-of", "json", path)
    return {s["codec_type"]: s for s in json.loads(data.stdout)["streams"]}


def subtitle_file(base, edl):
    subs = edl.get("subtitles", {})
    mode = subs.get("mode", "none")
    if mode == "none":
        return None
    if mode not in ("external", "burn"):
        raise ValueError("Invalid subtitles mode")
    subtitle = child(base, subs["file"])
    if not subtitle.is_file() or subtitle.suffix.lower() not in (".srt", ".ass"):
        raise ValueError("Expected an existing local SRT or ASS file")
    return subtitle


def render(ws, mode=None):
    base = ws.work("video")
    edl = read_json(child(base, "edl.json"), strict=True)
    validate_edit(edl)
    parts = timeline(base, edl)
    joins = join_durations(edl, len(parts))
    submode = edl.get("subtitles", {}).get("mode", "none")
    subtitle = subtitle_file(base, edl)
    target = edl.get("target", {})
    privacy = any(c.get("blur_regions") or c.get("mute_ranges") for c in edl["clips"])
    filters = privacy or any(joins) or any(edl.get("edges", {}).values()) or submode == "burn"
    compatible = not (filters or target) and copy_compatible(parts)
    mode = mode or edl.get("mode", "auto")
    if mode == "auto":
        mode = "lossless" if compatible else "normalized"
    if mode not in ("lossless", "normalized") or (mode == "lossless" and not compatible):
        raise ValueError("Incompatible lossless edit. Use normalized mode")
    out = ws.output("video")
    out.mkdir(parents=True, exist_ok=True)
    duration = sum(end - start for _, _, start, end in parts) - sum(joins)
    report = {"mode": mode, "copy_compatible": compatible, "warnings": [],
              "planned_duration": duration, "ranges": len(parts)}
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        scratch = Path(tmp)
        if mode == "lossless":
            # Relative names keep ffconcat safe even when the workspace contains quotes.
            with tempfile.NamedTemporaryFile(dir=base, suffix=".ffconcat", delete=False) as stream:
                listing = Path(stream.name)
            cwd = base
            ext = ".mkv"
            report["warnings"].append("Stream copy cuts are keyframe-aligned and may include preroll.")
        else:
            listing = None
            cwd = scratch
            ext = ".mov" if target.get("codec") == "prores" else ".mp4"
        output = child(out, "final" + ext)
        staged = scratch / output.name
        try:
            if listing:
                args = copy_command(parts, base, listing)
                report["concat"] = listing.read_text(encoding="ascii")
            else:
                burn = None
                if submode == "burn":
                    burn = scratch / ("captions" + subtitle.suffix.lower())
                    burn.write_bytes(subtitle.read_bytes())
                args, expected = normalized(parts, 0, burn, target, scratch=scratch, edl=edl)
                report.update(expected)
                report["graph_sha256"] = digest(scratch / "edit.ffgraph")
                report["mask_sha256"] = {p.name: digest(p) for p in scratch.glob("*.cmd")}
                duration = expected["planned_duration"]
            args = ["-nostdin", "-hide_banner", "-v", "error", "-y", *args, staged]
            result = run("ffmpeg", *args, cwd=cwd)
            report.update(command=result.args, cwd=str(cwd), output=str(output))
        finally:
            if listing:
                listing.unlink(missing_ok=True)
        actual = probe(staged)
        actual.pop("tags")
        video, audio = actual["video"], actual["audio"]
        if mode == "normalized":
            timing = report["stream_timing"] = stream_timing(staged)
            tolerance = .001
            checked = (abs(actual["duration"] - duration) <= tolerance
                       and int(timing["video"]["nb_frames"]) == expected["video_frames"]
                       and abs(float(timing["audio"]["duration"]) - duration) <= 1024 / RATE + .001
                       and all(abs(float(timing[k]["start_time"])) <= .001 for k in ("video", "audio"))
                       and all(video[key] == expected[key] for key in ("width", "height", "codec_name"))
                       and Fraction(video["fps"]) == Fraction(expected["fps"])
                       and audio and int(audio["sample_rate"]) == 48000 and audio["channels"] == 2
                       and all(video[k] == "bt709" for k in ("color_space", "color_transfer", "color_primaries")))
        else:
            original = parts[0][1]
            if abs(actual["duration"] - duration) > 0.1:
                report["warnings"].append("Duration differs by over 100 ms. Check boundaries or use normalized.")
            checked = (all(video[k] == original["video"][k] for k in ("width", "height", "codec_name"))
                       and (audio or {}).get("codec_name") == (original["audio"] or {}).get("codec_name"))
        if not checked or actual["duration"] <= 0:
            raise ValueError(f"Failed output validation: {actual}")
        report.update(validated=True, streams=actual)
        staged.replace(output)
        if submode == "external":
            sidecar = child(out, "final" + subtitle.suffix.lower())
            write_bytes(sidecar, subtitle.read_bytes())
            report["subtitles"] = str(sidecar)
    save_json(child(out, "render_report.json"), report)
    return report
