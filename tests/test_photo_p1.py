"""P1 and lightweight P2 acceptance tests. All media are generated in tmp_path."""
import csv
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import quote
from zipfile import ZipFile

from PIL import Image
import pytest

from media_studio.cli import main
from media_studio.common import digest, read_json, save_json
from media_studio.photo import delivery, pages, pp3, render
from media_studio.photo.decisions import import_decisions
from media_studio.photo.index import index


def cli(ws, capsys, command, *args):
    assert main(["photo", command, "--workspace", str(ws.root), *map(str, args)]) == 0
    return json.loads(capsys.readouterr().out)


def payload(result):
    page = Path(result["review"]).read_text(encoding="utf-8")
    assert 'id="batch"' in page and 'id="abBtn"' in page and 'id="group"' in page
    assert "data:image" not in page and "file:///" not in page
    return json.loads(page.split('<script id="data" type="application/json">')[1].split("</script>")[0])


def ballot(base, data, choices):
    assert len(data["cards"]) == len(choices)
    path = base / "incoming.json"
    photos = []
    for card, choice in zip(data["cards"], choices):
        entry = {"id": card["id"], "choice": choice, "memo": "check" if choice == "adjust" else ""}
        if "recipe_sha256" in card:
            entry["recipe_sha256"] = card["recipe_sha256"]
        photos.append(entry)
    save_json(path, {**data["header"], "photos": photos})
    return path


def prepare(studio, count):
    base, ws = studio["base"], studio["ws"]
    ids = studio["generate"](count)
    selection = base / "picked.json"
    save_json(selection, {"selected": ids})
    import_decisions(ws, selection)
    for i, ident in enumerate(ids):
        render.crop_preview(ws, ident, [.1, .1, .8, .8], angle=1 if not i else -1)
    return ids


def test_tune_group_style_precedence_and_reset(studio, capsys):
    base, ws = studio["base"], studio["ws"]
    a, b = prepare(studio, 2)
    crop = payload(pages.crop_review(ws))
    import_decisions(ws, ballot(base, crop, ["suggested", "original"]))
    preset = base / "group.pp3"
    preset.write_text(
        "[Exposure]\nCurveMode=FilmLike\nCurve=1;0;0;1;1;\nCompensation=-1\nSaturation=6\n"
        "[PostDemosaicSharpening]\nEnabled=false\nRadius=1.3\n"
        "[Rotation]\nDegree=29\n[Crop]\nEnabled=true\nW=7\nH=7\n"
        "[Resize]\nEnabled=true\nLongEdge=3\n[MetaData]\nMode=2\n", encoding="utf-8-sig")
    edits = base / "overrides.json"
    save_json(edits, {b: {"denoise_luma": 40, "exposure": .4, "hl_recovery": False,
                          "sharpening": False}})
    result = cli(ws, capsys, "tune", "--id", a, b, "--preset", preset, "--overrides", edits,
                 "--exposure", .2, "--denoise-luma", 38, "--denoise-detail", 65,
                 "--saturation", 1, "--hl-recovery", "Coloropp", "--sharpening")
    assert result["stats"]["size_measurements"] == 1
    for ident, luma, ev, enabled in ((a, 38, .2, True), (b, 40, .4, False)):
        profile = pp3.load(base / "recipes" / (ident + ".pp3"))
        preview = pp3.load(base / "tuned" / (ident + ".pp3"))
        assert preview.getboolean("Resize", "Enabled")
        assert preview.getint("Resize", "LongEdge") == 1600
        assert not profile.getboolean("Resize", "Enabled")
        assert profile.getint("MetaData", "Mode") == 0
        assert profile.getfloat("Exposure", "Compensation") == ev
        assert profile.getint("Exposure", "Saturation") == 1
        assert profile["Exposure"]["Curve"] == "1;0;0;1;1;"
        denoise = profile["Directional Pyramid Denoising"]
        assert denoise.getboolean("Enabled") and denoise.getint("Luma") == luma
        assert denoise.getint("Ldetail") == 65
        assert profile.getboolean("PostDemosaicSharpening", "Enabled") == enabled
        assert profile.getfloat("PostDemosaicSharpening", "Radius") == 1.3
        assert profile.getboolean("HLRecovery", "Enabled") == enabled
        assert profile.getboolean("Crop", "Enabled") == enabled
        assert profile.getfloat("Rotation", "Degree") == int(enabled)
        if enabled:
            assert profile["HLRecovery"]["Method"] == "Coloropp"
            assert profile.getint("Crop", "W") == 64
    file = base / "recipes" / (a + ".pp3")
    file.write_bytes(file.read_bytes() + b"\n[Noise]\nDirty=true\n")
    with pytest.raises(ValueError, match="edited externally"):
        render.tune(ws, [a])
    reset = cli(ws, capsys, "tune", "--id", a, "--reset-style", "--no-sharpening", "--no-hl-recovery")
    assert reset["stats"]["size_cache_hits"] == 1
    clean = pp3.load(file)
    assert clean.getfloat("Rotation", "Degree") == 1 and clean.getint("Crop", "W") == 64
    assert not clean.getboolean("PostDemosaicSharpening", "Enabled")
    assert not clean.getboolean("HLRecovery", "Enabled")
    assert all(k not in clean for k in ("Noise", "Directional Pyramid Denoising"))
    assert "Curve" not in clean["Exposure"] and clean.getfloat("Exposure", "Compensation") == 0
    render.tune(ws, [b], exposure=.1)
    assert "Curve" not in pp3.load(base / "recipes" / (b + ".pp3"))["Exposure"]
    with pytest.raises(ValueError, match="Reconfirm"):
        render.tune(ws, [a], original=True, reset_style=True)


@pytest.mark.parametrize("edit", [{"angle": .1}, {"saturation": 101}, {"denoise_detail": -1},
                                  {"hl_recovery": "bad"}, {"sharpening": "no"}])
def test_invalid_style_fails_before_development(studio, edit):
    ids = studio["generate"](2)
    file = studio["base"] / "changes.json"
    save_json(file, {ids[1]: edit})
    with pytest.raises(ValueError):
        render.tune(studio["ws"], ids, overrides=file)
    assert studio["calls"] == []


def test_combined_pages_partial_import_approval_and_stale_draft(studio, capsys):
    base, ws = studio["base"], studio["ws"]
    ids = prepare(studio, 3)
    groups = base / "groups.json"
    save_json(groups, {ids[0]: "day", ids[1]: "day", ids[2]: "</script>night"})
    result = cli(ws, capsys, "crop-review", "--groups", groups, "--id", *ids[:2])
    assert result["groups"] == 1 and result["omitted"] == ids[2:]
    data = payload(result)
    card = data["cards"][0]
    assert card["expected"] == [64, 48] and card["size_source"] == "estimated"
    assert card["image"].startswith("crops/") and card["preview"].startswith("previews/")
    path = ballot(base, data, ["suggested", "original"])
    cli(ws, capsys, "import-decisions", "--input", path, "--dry-run")
    assert not (base / "crop_decisions.json").exists()
    cli(ws, capsys, "import-decisions", "--input", path)
    part = payload(pages.crop_review(ws, ids[2:], groups))
    assert part["cards"][0]["group"] == "</script>night"
    import_decisions(ws, ballot(base, part, ["suggested"]))
    assert len(read_json(base / "crop_decisions.json")["photos"]) == 3
    assert payload(pages.crop_review(ws))["cards"][1]["choice"] == "original"
    render.tune(ws, ids, exposure=.3)
    result = cli(ws, capsys, "tune-review", "--groups", groups)
    assert result["count"] == 3 and result["groups"] == 2
    tone = payload(result)
    first, second, third = tone["cards"]
    assert first["image"].startswith("tuned/") and first["size_source"] == "measured"
    assert first["rect"] == [.1, .1, .8, .8] and first["angle"] == 1
    assert second["expected"] == [80, 60] and second["angle"] == 0
    assert third["angle"] == -1
    path = ballot(base, tone, ["approve", "adjust", "approve"])
    assert import_decisions(ws, path)["approved"] == ids[::2]
    render.tune(ws, ids[:1], exposure=-.2)
    repeated = import_decisions(ws, path)
    assert repeated["stale"] == ids[:1] and repeated["approved"] == ids[2:]
    restored = payload(pages.tune_review(ws))["cards"]
    assert "choice" not in restored[0] and restored[2]["choice"] == "approve"
    assert restored[1]["choice"] == "adjust" and restored[1]["memo"] == "check"
    (base / first["image"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="Stale draft"):
        pages.tune_review(ws)


def test_legacy_framing_and_display_estimate_do_not_override_raw(studio):
    base, ws = studio["base"], studio["ws"]
    a, b = prepare(studio, 2)
    doc = read_json(base / "photo_index.json")
    doc["photos"][0]["exif"] = {"ImageWidth": 120, "ImageHeight": 90, "Orientation": 6}
    save_json(base / "photo_index.json", doc)
    page = payload(pages.crop_review(ws, [a]))
    assert page["cards"][0]["expected"] == [72, 96]
    assert page["cards"][0]["size_source"] == "estimated"
    import_decisions(ws, ballot(base, page, ["suggested"]))
    session = read_json(base / "session.json")
    session.pop("crop_choices")  # P0 session with framing only
    save_json(base / "session.json", session)
    assert payload(pages.crop_review(ws))["cards"][0]["choice"] == "suggested"
    import_decisions(ws, ballot(base, payload(pages.crop_review(ws, [b])), ["original"]))
    render.tune(ws, [a, b])
    card = payload(pages.tune_review(ws))["cards"][0]
    assert card["size_source"] == "measured" and card["expected"] == [64, 48]


def test_stats_index_without_real_exiftool(studio, monkeypatch):
    ws = studio["ws"]
    monkeypatch.setattr("media_studio.photo.index.find_tool", lambda _: None)
    Image.new("RGB", (20, 20)).save(ws.inbox / "mini.jpg")
    result = index(ws)
    stats = read_json(studio["base"] / "photo_stats.json")["index"]
    assert stats == result["stats"] and stats["indexed"] == 1
    assert stats["elapsed_seconds"] >= 0 and stats["size_measurements"] == 0


@pytest.mark.parametrize("filename,expected", [
    ("card/DSC_3852.NEF", "DSC_3852"), ("x/CON.NEF", "_CON"),
    ("Lpt1.copy.nef", "_Lpt1.copy"), ('a?b:"*<>|.nef', "a_b______"),
    ("...  .nef", "photo"), ("x/空 格#.nef", "空 格#"), ("a:b.nef", "a_b"),
])
def test_windows_safe_names(filename, expected):
    assert delivery.clean_stem(filename) == expected


def test_multicard_incremental_and_verified_artifacts(studio, capsys):
    base, ws = studio["base"], studio["ws"]
    ids = studio["generate"](3)
    doc = read_json(base / "photo_index.json")
    for row, new in zip(doc["photos"], ("A/IMG_05.nef", "B/img_05.nef", "C/春 #1.nef")):
        file = ws.inbox / new
        file.parent.mkdir()
        (ws.inbox / row["raw"]).rename(file)
        row["raw"] = new
    save_json(base / "photo_index.json", doc)
    render.tune(ws, ids, size=(80, 60))
    render.finalize(ws, ids[1:2])  # the lexically later ID gets the bare name first
    initial = render.export(ws, name="source")
    folder = ws.output("photo")
    saved = folder / "img_05.jpg"
    assert initial["outputs"] == [str(saved)] and not (folder / "index.html").exists()
    original = digest(saved), saved.stat().st_mtime_ns
    render.finalize(ws, [ids[0], ids[2]])
    options = ("--name", "source", "--csv", "--zip", "--gallery")
    plan = cli(ws, capsys, "export", *options, "--dry-run")
    assert plan["skipped"] == ids[1:2]
    assert not any(Path(p).exists() for p in plan["artifacts"].values())
    result = cli(ws, capsys, "export", *options)
    assert result["actions"] == plan["actions"]
    assert result["stats"]["written"] == 2 and result["stats"]["skipped"] == 1
    assert result["stats"]["elapsed_seconds"] >= 0
    report = read_json(Path(result["report"]))
    assert all(r["stats"] == result["stats"] and r["verified"] for r in report)
    assert len({r["jpg"].casefold() for r in report}) == 3
    assert next(r["jpg"] for r in report if r["id"] == ids[0]).startswith("IMG_05__")
    assert read_json(base / "photo_stats.json")["export"] == result["stats"]
    files = {k: Path(p) for k, p in result["artifacts"].items()}
    html = files["gallery"].read_text(encoding="utf-8")
    assert html.count('loading="lazy"') == 3
    assert "base64" not in html and str(ws.root) not in html and "file:" not in html
    assert 'href="photos.zip"' in html and 'href="manifest.csv"' in html
    with files["csv"].open(encoding="utf-8-sig", newline="") as stream:
        manifest = list(csv.DictReader(stream))
    assert len(manifest) == 3
    with ZipFile(files["zip"]) as bundle:
        assert len(bundle.namelist()) == 6
        for row in manifest:
            assert Path(row["image"]).stem == Path(row["pp3"]).stem
            assert row["source"] in {p["raw"] for p in doc["photos"]}
            for field, key in (("image", "sha256"), ("pp3", "pp3_sha256")):
                assert quote(row[field]) in html
                assert sha256(bundle.read(row[field])).hexdigest() == row[key] == digest(folder / row[field])
    assert report[0]["stage_stats"] == read_json(base / "photo_stats.json")
    assert result["artifact_sha256"] == {k: digest(p) for k, p in files.items()}
    mtimes = {p: p.stat().st_mtime_ns for p in files.values()}
    again = cli(ws, capsys, "export", *options)
    assert all(p.stat().st_mtime_ns == mtime for p, mtime in mtimes.items())
    assert again["stats"]["skipped"] == 3 and not again["written"]
    for mode in ["source-id", "id"]:
        renamed = render.export(ws, name=mode)
        if mode == "source-id":
            # The duplicate already has the requested suffix from disambiguation.
            assert renamed["stats"]["copied"] == 2 and renamed["skipped"] == ids[:1]
            assert all("__" in Path(f).stem for f in renamed["outputs"])
        else:
            assert renamed["stats"]["copied"] == 3
            assert {Path(f).stem for f in renamed["outputs"]} == set(ids)
    assert render.export(ws, name="source")["stats"]["skipped"] == 3
    assert studio["calls"].count("export") == 3
    assert (digest(saved), saved.stat().st_mtime_ns) == original
    # A wrong member digest must leave the published archive and directory intact.
    before = {p.name: digest(p) for p in folder.iterdir()}
    report[0]["pp3_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="ZIP hash"):
        delivery.package(report, files["zip"])
    assert {p.name: digest(p) for p in folder.iterdir()} == before


@pytest.mark.parametrize("filename", ["index.html", "manifest.csv", "photos.zip", "SAMPLE0.JPG", "sample0.pp3"])
def test_foreign_outputs_never_overwritten(studio, filename):
    ws = studio["ws"]
    ids = studio["generate"](1)
    render.tune(ws, ids, size=(80, 60))
    render.finalize(ws, ids)
    foreign = ws.output("photo", filename)
    foreign.parent.mkdir(exist_ok=True)
    foreign.write_bytes(b"user file")
    with pytest.raises(ValueError, match="conflict"):
        render.export(ws, name="source", csv=True, zip=True, gallery=True)
    assert foreign.read_bytes() == b"user file" and studio["calls"] == ["preview"]
