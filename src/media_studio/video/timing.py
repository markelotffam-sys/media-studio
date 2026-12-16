"""Map source intervals onto a common integer video and audio clock."""
from fractions import Fraction

from .privacy import RATE, number


def fade_seconds(transition, *, legacy=False):
    if not isinstance(transition, dict) or set(transition) - {"type", "duration"}:
        raise ValueError("Invalid transition fields")
    kind = transition.get("type", "cut")
    duration = transition.get("duration", 0 if kind == "cut" else .25)
    if kind not in ("cut", "fade", "xfade") or not number(duration):
        raise ValueError("Expected cut or fade transition")
    if kind == "cut":
        # Old EDLs sometimes retain the previous duration when switching to cut.
        if duration != 0 and not (legacy and 0 <= duration <= 1):
            raise ValueError("A cut has zero duration")
        return 0
    elif not 0 < duration <= 1:
        raise ValueError("Use a fade of at most one second between ranges")
    return duration


def join_durations(edl, count):
    legacy = fade_seconds(edl.get("transition", {}), legacy=True)
    if "transitions" in edl:
        joins = edl["transitions"]
        if legacy or len(joins) != count - 1:
            raise ValueError("Expected one transition per join and no global fade")
        return [fade_seconds(join) for join in joins]
    if legacy and count < 2:
        raise ValueError("A fade requires at least two ranges")
    return [legacy] * (count - 1)


def output_format(parts, target):
    first = parts[0][1]["video"]
    width, height = first["width"], first["height"]
    if first["rotation"] % 180:
        width, height = height, width
    width, height = target.get("width", width + width % 2), target.get("height", height + height % 2)
    fps = Fraction(str(target.get("fps", first["fps"])))
    if not (1 <= fps <= 240 and all(type(n) is int and 2 <= n <= 16384 and n % 2 == 0
                                   for n in (width, height))):
        raise ValueError("Expected even dimensions and fps between 1 and 240")
    return width, height, fps


def frame_plan(parts, fps, joins, edges):
    def samples(frame):
        # Round absolute positions, never add rounded per-frame sample counts.
        return round(frame * RATE / fps)

    def frames(seconds):
        n = round(Fraction(str(seconds)) * fps)
        if seconds and not n:
            raise ValueError("Requested fade is shorter than one output frame")
        return n

    total = 0
    segments = []
    for i, (_, _, a, b) in enumerate(parts):
        length = round((Fraction(str(b)) - Fraction(str(a))) * fps)
        if length < 1:
            raise ValueError("Empty range after frame alignment")
        overlap = frames(joins[i - 1]) if i else 0
        if overlap and 2 * overlap > min(length, segments[-1]["frames"]):
            raise ValueError("Each adjacent range must last at least twice the fade duration")
        start = total - overlap
        end = start + length
        segments.append({"start_frame": start, "frames": length, "overlap": overlap,
                         "start_sample": samples(start), "samples": samples(end) - samples(start),
                         "overlap_samples": samples(total) - samples(start)})
        total = end

    intro, outro = (frames(edges.get(k, 0)) for k in ("intro", "outro"))
    if intro + outro > total:
        raise ValueError("Intro and outro exceed the edited duration")
    return {"segments": segments, "video_frames": total, "audio_samples": samples(total),
            "planned_duration": float(total / fps), "fps": str(fps),
            "intro_frames": intro, "outro_frames": outro, "intro_samples": samples(intro),
            "outro_samples": samples(total) - samples(total - outro)}
