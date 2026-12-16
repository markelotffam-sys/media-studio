from dataclasses import dataclass
import os
from pathlib import Path
import stat


def workspace_path(value=None):
    value = value or os.getenv("MEDIA_STUDIO_WORKSPACE")
    config = Path("config.toml")
    if not value and config.is_file():
        try:
            import tomllib
        except ImportError:  # Python 3.10
            import tomli as tomllib
        with config.open("rb") as stream:
            value = tomllib.load(stream).get("workspace")
    root = Path(value or "media-workspace").expanduser().resolve()
    if root.parent == root or any(p.name.lower() in AREAS for p in (root, *root.parents)):
        raise ValueError("Choose a dedicated workspace outside the three media folders")
    return root


AREAS = ("01_inbox", "02_work", "03_output")


def is_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        (getattr(info, "st_file_attributes", 0) or 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def child(base, *parts):
    """Confine untrusted JSON references and generated paths, including junctions."""
    path = base
    for part in parts:
        rel = Path(part)
        if rel.anchor or ".." in rel.parts or ":" in str(part):
            raise ValueError(f"Unsafe relative path: {part}")
        for name in rel.parts:
            path = path / name
            if is_link(path):
                raise ValueError(f"Linked path refused: {path}")
    if path.is_file() and path.stat().st_nlink > 1:
        raise ValueError(f"Hard-linked file refused: {path}")
    return path


@dataclass(frozen=True)
class Workspace:
    root: Path

    @property
    def inbox(self):
        return child(self.root, AREAS[0])

    def work(self, *parts):
        return child(self.root, AREAS[1], *parts)

    def output(self, *parts):
        return child(self.root, AREAS[2], *parts)

    def source_root(self, value=None):
        if value is None:
            if not self.inbox.is_dir():
                raise ValueError("Run workspace init first")
            return self.inbox
        root = Path(value).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"Source directory not found: {root}")
        if is_link(root):
            raise ValueError(f"Linked source directory refused: {root}")
        for protected in (self.work(), self.output()):
            if protected == root or protected in root.parents:
                raise ValueError("Source directory cannot live inside 02_work or 03_output")
        return root

    def sources(self, extensions, root=None):
        base = self.source_root(root)
        for folder, dirs, files in os.walk(base):
            folder = Path(folder)
            dirs[:] = sorted(name for name in dirs if not is_link(folder / name))
            for name in sorted(files):
                path = folder / name
                if path.suffix.lower() in extensions and not is_link(path) and path.is_file():
                    yield path
