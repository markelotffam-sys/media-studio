"""Paired photo review and RAW processing."""
from importlib.resources import files
from pathlib import Path


def template(name):
    try:
        root = files("media_studio.assets")
    except ModuleNotFoundError:  # running directly from src
        root = Path(__file__).resolve().parents[3] / "skills" / "raw-photo-curator" / "assets"
    return root.joinpath(name).read_text(encoding="utf-8")
