from configparser import ConfigParser
from io import StringIO
from fractions import Fraction
from math import isfinite
from pathlib import Path

from . import template
from ..common import write_bytes

PARAMS = {
    "exposure": ("Exposure", "Compensation", -5, 12),
    "highlights": ("Exposure", "HighlightCompr", 0, 500),
    "shadows": ("Exposure", "ShadowCompr", 0, 100),
    "contrast": ("Exposure", "Contrast", -100, 100),
    "temperature": ("White Balance", "Temperature", 1500, 60000),
    "tint": ("White Balance", "Green", 0.02, 10),
    "angle": ("Rotation", "Degree", -45, 45),
    "vignette": ("Vignetting Correction", "Amount", -100, 100),
    "saturation": ("Exposure", "Saturation", -100, 100),
    "denoise_luma": ("Directional Pyramid Denoising", "Luma", 0, 100),
    "denoise_detail": ("Directional Pyramid Denoising", "Ldetail", 0, 100),
}

STYLE_SECTIONS = ("Exposure", "White Balance", "Directional Pyramid Denoising",
                  "HLRecovery", "PostDemosaicSharpening", "Vignetting Correction")
RECOVERY = {k.lower(): k for k in ("Coloropp", "Blend", "Luminance", "CIELab", "Color")}
STYLE_KEYS = (set(PARAMS) - {"angle"}) | {"sharpening", "hl_recovery", "lens"}


def style_preset(path):
    """Import only style sections, never external files, EXIF, geometry or resize."""
    if path is None:
        return {}
    raw = ConfigParser(interpolation=None)
    raw.optionxform = str
    raw.read_string(Path(path).read_text(encoding="utf-8-sig"))
    if raw.defaults():
        raise ValueError("PP3 DEFAULT keys are not supported")
    style = {s: dict(raw[s]) for s in STYLE_SECTIONS if s in raw}
    if not style:
        raise ValueError("PP3 contains no supported style sections")
    for section, key, low, high in PARAMS.values():
        if key in style.get(section, {}) and not low <= float(style[section][key]) <= high:
            raise ValueError(f"Invalid preset {section}.{key}")
    return style


def baseline(style, previous=None):
    profile = load()
    for section, params in style.items():
        profile[section] = {**(dict(profile[section]) if section in profile else {}), **params}
    # Manual geometry survives a style-only tune, never import it from a preset.
    if previous is not None:
        for section in ("Rotation", "Crop"):
            profile[section] = dict(previous[section])
    return profile


def load(path=None):
    profile = ConfigParser(interpolation=None)
    profile.optionxform = str
    profile.read_string(template("neutral.pp3"))
    if path:
        profile.read_string(path.read_text(encoding="utf-8-sig"))
    return profile


def save(profile, path):
    stream = StringIO()
    profile.write(stream, space_around_delimiters=False)
    write_bytes(path, stream.getvalue().encode("utf-8"))


def validate_geometry(crop, ratio=None):
    if (not isinstance(crop, (list, tuple)) or len(crop) != 4
            or any(type(v) not in (int, float) for v in crop)):
        raise ValueError("Expected four numeric crop coordinates")
    if ratio is not None and not isinstance(ratio, str):
        raise ValueError("Expected a ratio such as 3:2")
    x, y, w, h = crop
    if not (0 <= x < x + w <= 1 and 0 <= y < y + h <= 1):
        raise ValueError("Crop must be inside the image, normalized as x y width height")
    if ratio:
        aspect = float(Fraction(ratio.replace(":", "/")))
        if not isfinite(aspect) or aspect <= 0:
            raise ValueError("Expected a positive aspect ratio")
        return aspect


def box(crop, size, ratio=None):
    aspect = validate_geometry(crop, ratio)
    x, y, w, h = crop
    if not size or min(size) <= 0:
        raise ValueError("Missing RAW dimensions. Supply --size WIDTH HEIGHT after orientation")
    width, height = size
    if aspect:
        # Fit the requested ratio inside the proposed box, preserving its center.
        new_w = min(w, h * height * aspect / width)
        new_h = min(h, w * width / (aspect * height))
        x, y, w, h = x + (w - new_w) / 2, y + (h - new_h) / 2, new_w, new_h
    left, top = round(x * width), round(y * height)
    right, bottom = round((x + w) * width), round((y + h) * height)
    if right <= left or bottom <= top:
        raise ValueError("Empty pixel crop")
    return left, top, right - left, bottom - top


def update(profile, *, size=None, crop=None, ratio=None, lens=None, original=False,
           hl_recovery=None, sharpening=None, **options):
    if hl_recovery is not None:
        value = str(hl_recovery).lower()
        if value in ("off", "false"):
            profile["HLRecovery"] = {"Enabled": "false"}
        else:
            method = "Coloropp" if value in ("true", "on") else RECOVERY.get(value)
            if not method:
                raise ValueError("Unsupported highlight recovery method")
            profile["HLRecovery"] = {"Enabled": "true", "Method": method}
    if sharpening is not None:
        if not isinstance(sharpening, bool):
            raise ValueError("sharpening must be a boolean")
        section = "PostDemosaicSharpening"
        if section not in profile:
            profile.add_section(section)
        profile[section]["Enabled"] = str(sharpening).lower()
    if any(options.get(k) is not None for k in ("denoise_luma", "denoise_detail")):
        section = "Directional Pyramid Denoising"
        if section not in profile:
            profile.add_section(section)
        profile[section].update(Enabled="true", LMethod="SLI")
    if original:
        if crop is not None or ratio or options.get("angle"):
            raise ValueError("Original framing cannot be combined with crop, ratio or rotation")
        profile["Crop"] = dict(load()["Crop"])
        profile["Rotation"]["Degree"] = "0"
    for name, value in options.items():
        if value is None:
            continue
        section, key, low, high = PARAMS[name]
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}")
        profile[section][key] = str(value)
        if section == "White Balance":
            profile[section]["Setting"] = "Custom"
    if crop is not None or ratio:
        rect = box(crop or [0, 0, 1, 1], size, ratio)
        profile["Crop"].update(dict(zip(("X", "Y", "W", "H"), map(str, rect))))
        full = not ratio and list(crop) == [0, 0, 1, 1]
        profile["Crop"].update(Enabled="false" if full else "true", FixedRatio="true" if ratio else "false",
                               Ratio=ratio or "As Image")
    if profile.getfloat("Rotation", "Degree") or original or profile.has_section("Common Properties"):
        if not profile.has_section("Common Properties"):
            profile.add_section("Common Properties")
        profile["Common Properties"]["AutoFill"] = "false"
    if lens is not None:
        profile["LensProfile"].update(LcMode="lfauto" if lens else "none",
                                      UseDistortion=str(lens).lower(), UseVignette=str(lens).lower())
    profile["Resize"]["Enabled"] = "false"
    profile["MetaData"]["Mode"] = "0"
