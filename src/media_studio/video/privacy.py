"""Source-time privacy instructions, applied before joining normalized segments."""
from bisect import bisect_right
from fractions import Fraction
from math import ceil, floor, isfinite

RATE = 48000
RAMP = round(.012 * RATE)


def number(value):
    return type(value) in (float, int) and isfinite(value)


def check_privacy(entry, duration=float("inf")):
    regions = entry.get("blur_regions", [])
    if not isinstance(regions, list):
        raise ValueError("Expected blur_regions array")
    for region in regions:
        if not isinstance(region, dict) or set(region) - {"kind", "keyframes"}:
            raise ValueError("Unsupported blur_regions fields")
        if not isinstance(region.get("kind", ""), str):
            raise ValueError("Expected a string kind")
        points = region.get("keyframes")
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError("Expected at least two blur keyframes")
        last = -1
        for point in points:
            if not isinstance(point, list) or len(point) != 5 or not all(map(number, point)):
                raise ValueError("Expected [source_seconds, left, top, right, bottom]")
            t, x, y, right, bottom = point
            if not (last < t <= duration and t >= 0 and
                    0 <= x < right <= 1 and 0 <= y < bottom <= 1):
                raise ValueError("Invalid blur keyframe time or normalized coordinates")
            last = t
    mutes = entry.get("mute_ranges", [])
    if not isinstance(mutes, list):
        raise ValueError("Expected mute_ranges array")
    last = 0
    for pair in mutes:
        if (not isinstance(pair, list) or len(pair) != 2 or not all(map(number, pair))
                or not last <= pair[0] < pair[1] <= duration):
            raise ValueError("Invalid mute_ranges, expected sorted disjoint source intervals")
        last = pair[1]


def mute_filter(ranges, start, end):
    gains = []
    for a, b in ranges:
        if a < end and b > start:
            first = floor((Fraction(str(a)) - Fraction(str(start))) * RATE)
            last = ceil((Fraction(str(b)) - Fraction(str(start))) * RATE)
            # Put both ramps OUTSIDE the protected interval.
            gains.append(f"clip(max({first}-n,n-({last}))/{RAMP},0,1)")
    if not gains:
        return ""
    return ",aeval=exprs='val(ch)*" + "*".join(gains) + "':channel_layout=same"


def rectangle(points, time, width, height):
    """Interpolate corners, then round outwards to chroma sample boundaries."""
    i = bisect_right(points, time, key=lambda p: p[0])
    i = min(max(i, 1), len(points) - 1)
    a, b = points[i - 1], points[i]
    ratio = max(0, min(1, (time - a[0]) / (b[0] - a[0])))
    coords = [x + (y - x) * ratio for x, y in zip(a[1:], b[1:])]
    left, top, right, bottom = [
        2 * rounding(q * size / 2) for q, size, rounding in
        zip(coords, (width, height, width, height), (floor, floor, ceil, ceil))
    ]
    return left, top, right - left, bottom - top


def blur_graph(index, entry, start, end, frames, fps, width, height, pix, scratch):
    """Generate only changed coordinates. Reuse drawbox slots across disjoint tracks."""
    boxes = {}
    origin = Fraction(str(start))
    for region in entry.get("blur_regions", []):
        points = region["keyframes"]
        a, b = points[0][0], points[-1][0]
        if b <= start or a >= end:
            continue
        first = max(0, floor((Fraction(str(a)) - origin) * fps))
        last = min(frames, ceil((Fraction(str(b)) - origin) * fps))
        for n in range(first, last):
            box = rectangle(points, float(origin + n / fps), width, height)
            boxes.setdefault(n, []).append(box)
    source = f"[scaled{index}]"
    target = f"[v{index}]"
    if not boxes:
        return [source + "null" + target]
    if scratch is None:
        raise ValueError("Dynamic blur requires a filter script directory")

    slots = max(map(len, boxes.values()))
    off = (width + 2, 0, 2, 2)
    names = [f"drawbox@mask{index}_{j}" for j in range(slots)]
    previous = [off] * slots
    windows = []
    name = f"mask{index}.cmd"
    with (scratch / name).open("w", encoding="ascii", newline="\n") as commands:
        for n in sorted(set(boxes) | {n + 1 for n in boxes}):
            current = boxes.get(n, [])
            if current:
                if windows and windows[-1][1] == n:
                    windows[-1][1] += 1
                else:
                    windows.append([n, n + 1])
            current = current + [off] * (slots - len(current))
            changes = [f"{slot} {field} {new}" for slot, before, after in zip(names, previous, current)
                       for field, old, new in zip("xywh", before, after) if old != new]
            if changes:
                # A midpoint avoids microsecond rounding on rational frame rates.
                when = max(0, (n - .5) / float(fps))
                commands.write(f"{when:.9f} " + ",".join(changes) + ";\n")
            previous = current

    active = "+".join(f"between(n,{a},{b-1})" for a, b in windows)
    draw = ",".join(f"{slot}=x={off[0]}:y=0:w=2:h=2:color=white:t=fill" for slot in names)
    radius = max(2, round(min(width, height) * .032))
    # A boxblur radius must be strictly below half of each plane's shorter
    # dimension. Subsampled chroma on a tiny canvas cannot fit that kernel.
    blur = (f"boxblur=lr={radius}:lp=3:cr={radius//2}:cp=3"
            if min(width, height) >= 8 else "gblur=sigma=2")
    # lut's maxval is the legal *video* white (235/940), but maskedmerge
    # needs full integer white. Restore depth after drawbox before thresholding.
    peak = 1023 if pix.endswith("10le") else 255
    white = ":".join(f"{plane}='if(gt(val,0),{peak},0)'" for plane in "yuv")
    return [
        f"{source}split=3[base{index}][soft{index}][mask{index}]",
        f"[soft{index}]{blur}:enable='{active}'[blur{index}]",
        f"[mask{index}]lut=y=0:u=0:v=0,sendcmd=f={name},{draw},format={pix},lut={white}[matte{index}]",
        f"[base{index}][blur{index}][matte{index}]maskedmerge=planes=7:"
        f"enable='{active}'{target}",
    ]
