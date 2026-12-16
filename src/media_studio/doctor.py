from importlib.util import find_spec
import platform

from .common import find_tool


def doctor():
    tools = {"ffmpeg": ("Gyan.FFmpeg", "ffmpeg", "ffmpeg"),
             "ffprobe": ("Gyan.FFmpeg", "ffmpeg", "ffmpeg"),
             "exiftool": ("OliverBetz.ExifTool", "exiftool", "libimage-exiftool-perl"),
             "rawtherapee-cli": ("RawTherapee.RawTherapee", "rawtherapee", "rawtherapee")}
    report = {"python": platform.python_version()}
    for name, (windows, mac, linux) in tools.items():
        path = find_tool(name)
        report[name] = {"path": path}
        if not path:
            report[name]["install"] = [f"winget search {windows}", f"brew install {mac}",
                                       f"sudo apt install {linux}", "Add executable to PATH"]
    packages = {"Pillow": ("PIL", "photo previews, crop and comparison"),
                "opencv-python": ("cv2", "accelerated sharpness scoring"),
                "faster-whisper": ("faster_whisper", "offline subtitle drafts")}
    for name, (module, feature) in packages.items():
        available = find_spec(module) is not None
        report[name] = {"available": available, "optional": feature}
        if not available:
            report[name]["install"] = f"python -m pip install {name}"
    return report
