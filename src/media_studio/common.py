import hashlib
import json
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

EXIF_TAGS = (
    "-DateTimeOriginal", "-CreateDate", "-Model", "-Make", "-Orientation",
    "-ImageWidth", "-ImageHeight", "-ExifImageWidth", "-ExifImageHeight",
    "-ISO", "-FNumber", "-ExposureTime", "-FocalLength",
    "-SubSecDateTimeOriginal", "-ShutterCount", "-Compression", "-BitsPerSample",
    "-CropMode", "-RawImageSize",
)


def windows_candidates(name):
    """Only check local installation roots, never scan the album or workspace."""
    roots = [Path(os.environ[key]) for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")
             if os.environ.get(key)]
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Programs")
    for root in dict.fromkeys(roots):
        if not root.is_absolute():
            continue
        if name == "exiftool":
            yield root / "ExifTool" / "ExifTool.exe"
        elif name == "rawtherapee-cli":
            base = root / "RawTherapee"
            yield base / "rawtherapee-cli.exe"
            versions = [p for p in base.glob("*") if all(i.isdecimal() for i in p.name.split("."))]
            for version in sorted(versions, key=lambda p: tuple(map(int, p.name.split("."))), reverse=True):
                yield version / "rawtherapee-cli.exe"


def find_tool(name):
    path = shutil.which(name)
    if path or sys.platform != "win32" or name not in ("exiftool", "rawtherapee-cli"):
        return path
    for candidate in windows_candidates(name):
        path = shutil.which(str(candidate))
        if path:
            return path
    return None


def run(tool, *args, cwd=None):
    exe = find_tool(tool)
    if not exe:
        raise RuntimeError(f"Missing {tool}. Run media-studio doctor")
    result = subprocess.run([exe, *map(str, args)], cwd=cwd, capture_output=True,
                            stdin=subprocess.DEVNULL)
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace") or result.stdout.decode("utf-8", "replace")
        raise RuntimeError(f"{tool} failed ({result.returncode}): {detail[-2000:]}")
    return result


def exif(path):
    if not find_tool("exiftool"):
        return {}
    result = run("exiftool", "-j", "-n", "-charset", "filename=UTF8", *EXIF_TAGS, path)
    return json.loads(result.stdout)[0]


def exif_batch(paths, chunk_size=200):
    items = list(paths)
    exe = find_tool("exiftool")
    if not items or not exe:
        return {}, {}
    metadata, errors = {}, {}

    def key(value):
        return os.path.normcase(os.path.abspath(str(value)))

    for start in range(0, len(items), chunk_size):
        chunk = items[start:start + chunk_size]
        payload = ("\n".join(str(path) for path in chunk) + "\n").encode("utf-8")
        result = subprocess.run(
            [exe, "-j", "-n", "-charset", "filename=UTF8", *EXIF_TAGS, "-@", "-"],
            input=payload,
            capture_output=True,
        )
        parsed = {}
        if result.returncode == 0 and result.stdout:
            try:
                for entry in json.loads(result.stdout.decode("utf-8", "replace")):
                    source = entry.get("SourceFile")
                    if source:
                        parsed[key(source)] = entry
            except (json.JSONDecodeError, TypeError, AttributeError):
                parsed = {}
        for path in chunk:
            hit = parsed.get(key(path))
            if hit is not None:
                metadata[path] = hit
                continue
            try:
                metadata[path] = exif(path)
            except (RuntimeError, ValueError) as exc:
                errors[path] = str(exc)
                metadata[path] = {}
    return metadata, errors


def timestamp(*values):
    for value in values:
        if not value:
            continue
        value = str(value)
        try:
            iso = value[:10].replace(":", "-") + value[10:].replace("Z", "+00:00")
            parsed = datetime.fromisoformat(iso)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return parsed
        except ValueError:
            continue
    return None


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def read_json(path, *, strict=False):
    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate field in {path.name}: {key}")
            result[key] = value
        return result

    def nonfinite(value):
        raise ValueError(f"Invalid number in {path.name}: {value}")

    options = {"object_pairs_hook": unique_fields, "parse_constant": nonfinite} if strict else {}
    return json.loads(path.read_text(encoding="utf-8-sig"), **options)


def save_json(path, data):
    write_bytes(path, (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
                .encode("utf-8"))


def write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
