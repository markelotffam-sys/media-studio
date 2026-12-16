"""Shared generated photo fixture. No private photos or external decoder."""
from PIL import Image
import pytest

from media_studio.common import digest, save_json
from media_studio.config import Workspace
from media_studio.photo import pp3, render
from media_studio.workspace import init


@pytest.fixture
def studio(tmp_path, monkeypatch):
    ws = Workspace(tmp_path / "workspace")
    init(ws)
    binary = tmp_path / "engine"
    binary.write_bytes(b"v1")
    monkeypatch.setattr(render, "find_tool", lambda _: str(binary))
    monkeypatch.setattr("media_studio.photo.verification.exif", lambda _: {})
    source = {"Make": "Test", "Model": "Camera", "ISO": 200, "Orientation": 1,
              "FNumber": 4, "ExposureTime": 0.125, "FocalLength": 24,
              "DateTimeOriginal": "2025:01:01 12:00:01", "ExifImageWidth": 80, "ExifImageHeight": 60}
    base = ws.work("photo")
    state = {"calls": [], "source": source, "engine": binary, "base": base, "ws": ws}

    def generate(count):
        photos = []
        for n in range(count):
            ident = f"{n:016x}"
            raw = ws.inbox / f"sample{n}.nef"
            raw.write_bytes(f"raw-{n}".encode())
            preview = f"previews/{ident}.jpg"
            (base / "previews").mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (80, 60)).save(base / preview)
            photos.append(dict(id=ident, raw=raw.name, raw_sha256=digest(raw), raw_size=[88, 64],
                               jpg=None, preview=preview, exif=source, status="raw_only", quality={},
                               burst_group_id=n, recommendation="keep", reasons=[]))
        save_json(base / "photo_index.json", {"photos": photos})
        save_json(base / "session.json", {"selected": [], "final": {}})
        return [row["id"] for row in photos]

    def fake_render(raw, profile, output, kind):
        config = pp3.load(profile)
        small = config.getboolean("Resize", "Enabled")
        crop = config.getboolean("Crop", "Enabled")
        state["calls"].append("preview" if small else "export" if ws.output() in output.parents else "probe")
        size = tuple(config.getint("Crop", k) for k in "WH") if crop else (80, 60)
        exif = Image.Exif()
        exif[271], exif[272] = "Test", "Camera"
        exif[34855] = state.get("iso", 200)
        exif[36867] = source["DateTimeOriginal"]
        exif[33437], exif[33434], exif[37386] = 4, 0.125, 24
        output.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", state.get("size", size), "blue").save(output, exif=exif)

    state["generate"] = generate
    monkeypatch.setattr(render, "develop", fake_render)
    return state
