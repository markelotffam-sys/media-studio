"""Name and publish local, portable photo deliveries from verified receipts."""
import csv
from hashlib import sha256
from html import escape
from io import StringIO
from pathlib import Path, PureWindowsPath
import re
from tempfile import NamedTemporaryFile
import unicodedata
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from ..common import digest, read_json, save_json, write_bytes
from ..config import child

RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])$", re.I)
ARTIFACTS = {"csv": "manifest.csv", "zip": "photos.zip", "gallery": "index.html"}


def clean_stem(raw):
    # Sanitize an illegal colon even when it follows a single letter.
    stem = re.split(r"[/\\]", str(raw))[-1].rsplit(".", 1)[0]
    stem = unicodedata.normalize("NFC", re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem))
    # Leave room for a collision suffix, extension and a normal workspace prefix.
    stem = stem[:100].strip(" .") or "photo"
    if RESERVED.fullmatch(stem.split(".")[0].rstrip()):
        stem = "_" + stem
    return stem


def folded(stem):
    return unicodedata.normalize("NFC", stem).rstrip(" .").casefold()


def filenames(rows, ids, name, records):
    """Reserve prior stems before assigning new ones, independent of batch order."""
    if name not in ("source", "source-id", "id"):
        raise ValueError("Invalid photo naming mode")
    used, names = {}, {}
    for record in records:
        if not record.get("verified"):
            continue
        stem = Path(record["pp3"]).stem
        ident = record["id"]
        used[folded(stem)] = ident
        if ident in ids and record.get("name_mode", "id") == name:
            names[ident] = stem
    for ident in sorted(ids):
        if ident in names:
            continue
        stem = ident if name == "id" else clean_stem(rows[ident]["raw"])
        if name == "source-id" or used.get(folded(stem), ident) != ident:
            for length in (8, 12, 16):
                candidate = stem + "__" + ident[:length]
                if used.get(folded(candidate), ident) == ident:
                    stem = candidate
                    break
            else:
                raise ValueError(f"Cannot disambiguate filename for {ident}")
        used[folded(stem)] = ident
        names[ident] = stem
    if len(set(map(folded, names.values()))) != len(names):
        raise ValueError("Conflicting saved photo names")
    return names


def existing_names(folder):
    names = {}
    if folder.is_dir():
        for path in folder.iterdir():
            key = folded(path.name)
            # Multiple aliases on a case-sensitive disk would collide on Windows.
            names[key] = None if key in names else path.name
    return names


def check_artifacts(ws, enabled, existing):
    paths = {k: ws.output("photo", ARTIFACTS[k]) for k in enabled}
    state = ws.work("photo", "delivery_files.json")
    owned = read_json(state, strict=True) if state.exists() else {}
    for p in paths.values():
        if (existing.get(folded(p.name), p.name) != p.name or
                p.exists() and (not p.is_file() or digest(p) != owned.get(p.name))):
            raise ValueError(f"Output conflict: {p.name}")
    return paths, owned


def _cell(value):
    text = str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def manifest(entries):
    out = StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["id", "source", "image", "pp3", "width", "height", "bytes",
                     "DateTimeOriginal", "ISO", "sha256", "pp3_sha256"])
    for r in entries:
        writer.writerow(map(_cell, [r["id"], r["camera_file"], r[r["kind"]], r["pp3"],
                                     r["width"], r["height"], r["bytes"],
                                     r["exif"].get("DateTimeOriginal", ""), r["exif"].get("ISO", ""),
                                     r["sha256"], r["pp3_sha256"]]))
    return out.getvalue().encode("utf-8-sig")


def gallery(entries, paths):
    links = " ".join(f'<a href="{quote(paths[k].name)}" download>{label}</a>'
                     for k, label in (("zip", "下载 ZIP"), ("csv", "成片清单")) if k in paths)
    cards = []
    for row in entries:
        src, pp3 = quote(row[row["kind"]]), quote(row["pp3"])
        label = escape(PureWindowsPath(row["camera_file"]).stem)
        cards.append(f'<article><a href="{src}" target="_blank" rel="noopener">'
                     f'<img loading="lazy" decoding="async" src="{src}" alt="{label}"></a>'
                     f'<div><strong>{label}</strong> {row["width"]} × {row["height"]}</div>'
                     f'<a href="{src}" download>成片</a> <a href="{pp3}" download>PP3</a></article>')
    return (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>成片画廊</title><style>'
            'body{background:#111618;color:#e7eded;font:15px/1.8 system-ui;margin:4vw}'
            'header{display:flex;align-items:center;flex-wrap:wrap;gap:14px}h1{margin-right:auto}'
            'main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(300px,100%),1fr));gap:24px}'
            'img{width:100%;height:42vh;object-fit:contain;background:#0c1011}'
            'a{color:#9ce3ce;margin-right:12px}strong{margin-right:1em}article{overflow-wrap:anywhere}'
            f'</style><header><h1>成片画廊 · {len(entries)} 张</h1>{links}</header>'
            f'<main>{"".join(cards)}</main></html>').encode("utf-8")


def members(entries):
    files = {}
    for row in entries:
        for field, checksum in ((row["kind"], "sha256"), ("pp3", "pp3_sha256")):
            filename = row[field]
            if filename in files or Path(filename).name != filename:
                raise ValueError("Duplicate or non-local ZIP entry")
            files[filename] = row[checksum]
    return files


def package(entries, target):
    files = members(entries)
    with NamedTemporaryFile(dir=target.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        with ZipFile(temp, "w", allowZip64=True) as z:
            for filename in files:
                z.write(child(target.parent, filename), filename,
                        ZIP_DEFLATED if filename.endswith(".pp3") else ZIP_STORED)
        with ZipFile(temp) as z:
            if z.namelist() != list(files):
                raise ValueError("ZIP member mismatch")
            for filename, expected in files.items():
                checksum = sha256()
                with z.open(filename) as member:
                    for block in iter(lambda: member.read(1024 * 1024), b""):
                        checksum.update(block)
                if checksum.hexdigest() != expected:
                    raise ValueError(f"ZIP hash mismatch: {filename}")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def publish(ws, entries, paths, owned):
    from .decisions import semantic_digest

    if not paths:
        return
    ws.output("photo").mkdir(parents=True, exist_ok=True)
    for kind in ("zip", "csv", "gallery"):
        if kind not in paths:
            continue
        path = paths[kind]
        if path.exists() and digest(path) != owned.get(path.name):
            raise ValueError(f"Destination changed: {path.name}")
        if kind == "zip":
            # Reuse only an unchanged, previously verified archive for this exact list.
            fingerprint = semantic_digest(list(members(entries).items()))
            if path.exists() and owned.get("zip_members_sha256") == fingerprint:
                continue
            package(entries, path)
            owned["zip_members_sha256"] = fingerprint
        else:
            data = manifest(entries) if kind == "csv" else gallery(entries, paths)
            if path.exists() and owned.get(path.name) == sha256(data).hexdigest():
                continue
            write_bytes(path, data)
        owned[path.name] = digest(path)
        save_json(ws.work("photo", "delivery_files.json"), owned)
