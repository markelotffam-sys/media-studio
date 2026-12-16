"""P0 workflows with tiny generated JPEGs, no private media or installed decoder."""
from pathlib import Path

import pytest

from media_studio.cli import main
from media_studio.common import digest, read_json, save_json
from media_studio.photo import pp3, render
from media_studio.photo.decisions import import_decisions, semantic_digest
from media_studio.photo.index import index
from media_studio.photo.review import review_page


def test_incremental_7_103_103(studio):
    ws, base = studio["ws"], studio["base"]
    ids = studio["generate"](103)
    render.tune(ws, ids, size=[80, 60], exposure=0.3)
    render.finalize(ws, ids[:7])
    assert set(render.export(ws, dry_run=True)["actions"].values()) == {"create"}
    assert not (base / "export_verification.json").exists()
    assert studio["calls"].count("export") == 0
    first = render.export(ws)
    assert first["written"] == ids[:7]
    paths = [Path(name).with_suffix(ext) for name in first["outputs"] for ext in (".jpg", ".pp3")]
    hashes = {p: (digest(p), p.stat().st_mtime_ns) for p in paths}
    render.finalize(ws, ids[7:])
    plan = render.export(ws, dry_run=True)
    assert plan["skipped"] == ids[:7]
    second = render.export(ws)
    assert second["written"] == ids[7:]
    assert second["actions"] == plan["actions"]
    third = render.export(ws)
    assert third["written"] == [] and third["skipped"] == ids
    assert studio["calls"].count("export") == 103
    assert all((digest(p), p.stat().st_mtime_ns) == value for p, value in hashes.items())
    report = read_json(base / "export_verification.json")
    assert len(report) == 103 and all(row["verified"] and row["exif_checked"] for row in report)
    for row in report:
        assert row["exif"]["ISO"] == 200
        assert row["exif"]["DateTimeOriginal"] == studio["source"]["DateTimeOriginal"]
        assert row["sha256"] == digest(ws.output("photo", row["jpg"]))
        assert row["pp3_sha256"] == digest(ws.output("photo", row["pp3"]))
    render.tune(ws, [ids[0]], exposure=1)
    assert set(read_json(base / "session.json")["final"]) == set(ids[1:])
    render.finalize(ws, ids[:1])
    assert render.export(ws)["written"] == ids[:1]


def test_geometry_cache_sources_and_reset(studio):
    ws, base = studio["ws"], studio["base"]
    one, two, three = studio["generate"](3)
    args = {"angle": -2, "crop": [0.1, 0.1, 0.8, 0.8]}
    assert render.tune(ws, [one], **args)["size_sources"][one] == "measured"
    assert render.tune(ws, [two], infer_size=True, **args)["size_sources"][two] == "inferred"
    assert studio["calls"].count("probe") == 1
    profile = pp3.load(base / "recipes" / (two + ".pp3"))
    assert profile.getfloat("Rotation", "Degree") == -2
    assert not profile.getboolean("Common Properties", "AutoFill")
    assert [profile.getint("Crop", k) for k in "WH"] == [64, 48]
    override = render.tune(ws, [three], size=(78, 60), **args)
    assert override["size_sources"][three] == "override"
    assert render.tune(ws, [three], **args)["size_sources"][three] == "measured"
    assert studio["calls"].count("probe") == 2
    render.tune(ws, [one], original=True)
    full = pp3.load(base / "recipes" / (one + ".pp3"))
    assert full.getfloat("Rotation", "Degree") == 0
    assert not full.getboolean("Crop", "Enabled") and not full.getboolean("Resize", "Enabled")
    assert not full.getboolean("Common Properties", "AutoFill")
    payload = read_json(base / "photo_index.json")
    for i, (key, value) in enumerate([("Orientation", 8), ("Model", "Other")], 3):
        payload["photos"][0]["exif"][key] = value
        save_json(base / "photo_index.json", payload)
        render.tune(ws, [one], infer_size=True, **args)
        assert studio["calls"].count("probe") == i
    studio["engine"].write_bytes(b"v2-upgrade")
    render.tune(ws, [one], infer_size=True, **args)
    assert studio["calls"].count("probe") == 5


def test_decisions_semantic_hash_and_single_draft_invalidation(studio):
    ws, base = studio["ws"], studio["base"]
    ids = studio["generate"](2)
    src = base / "incoming.json"
    save_json(src, {"selected": ids})
    src.write_bytes(src.read_bytes().rstrip())
    selection = digest(src)
    review_page(ws, src)
    assert semantic_digest({"selected": ids}) != semantic_digest({"selected": ids[::-1]})
    assert digest(base / "selection.json") != selection
    for i in ids:
        render.crop_preview(ws, i, [0.1, 0.1, 0.8, 0.8], angle=1)
    proposals = read_json(base / "crop_proposals.json")
    assert all(p["angle"] == 1 and p["angle_convention"] == "ccw-positive" for p in proposals)
    crop = dict(stage="crop_review", selection_sha256=selection,
                proposals_sha256=semantic_digest(proposals),
                photos=[dict(id=i, choice="suggested") for i in ids])
    save_json(src, crop)
    assert main(["photo", "import-decisions", "--workspace", str(ws.root), "--input", str(src),
                 "--dry-run"]) == 0
    assert "framing" not in read_json(base / "session.json")
    import_decisions(ws, src)
    assert not read_json(base / "session.json")["final"]
    result = render.tune(ws, ids)
    assert pp3.load(base / "recipes" / (ids[0]+".pp3")).getfloat("Rotation", "Degree") == 1
    ballot = dict(stage="tone_review", selection_sha256=semantic_digest({"selected": ids}),
                  crop_decisions_sha256=semantic_digest(crop), drafts_sha256=result["drafts_sha256"],
                  photos=[dict(id=d["id"], recipe_sha256=d["recipe_sha256"], choice="approve")
                          for d in read_json(base / "draft_check.json")])
    save_json(src, ballot)
    assert import_decisions(ws, src)["approved"] == ids
    render.tune(ws, ids[:1], exposure=0.5)
    repeated = import_decisions(ws, src)
    assert repeated["approved"] == ids[1:] and repeated["stale"] == ids[:1]
    assert list(read_json(base / "session.json")["final"]) == ids[1:]
    original = digest(base / "session.json")
    for change in [dict(photos=ballot["photos"] * 2), dict(drafts_sha256="f"*64),
                   dict(selection_sha256="bad"), dict(photos=[dict(id=ids[0], choice="allow")])]:
        save_json(src, {**ballot, **change})
        with pytest.raises(ValueError):
            import_decisions(ws, src)
        assert digest(base / "session.json") == original
    src.write_text('{"selected":[],"selected":[]}', encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate field"):
        import_decisions(ws, src)


@pytest.mark.parametrize("fault", ["iso", "size"])
def test_invalid_render_not_published(studio, fault):
    ws = studio["ws"]
    ids = studio["generate"](1)
    render.tune(ws, ids, size=[80, 60])
    render.finalize(ws, ids)
    studio[fault] = 3200 if fault == "iso" else (70, 60)
    with pytest.raises(ValueError, match="EXIF|dimensions"):
        render.export(ws)
    assert not list(ws.output("photo").glob("*"))
    assert not (studio["base"] / "export_verification.json").exists()
    del studio[fault]
    assert render.export(ws)["written"] == ids


@pytest.mark.parametrize("ext", [".jpg", ".pp3"])
def test_changed_outputs_protected_and_missing_outputs_repaired(studio, ext):
    ws = studio["ws"]
    ids = studio["generate"](1)
    render.tune(ws, ids)
    render.finalize(ws, ids)
    path = Path(render.export(ws)["outputs"][0]).with_suffix(ext)
    assert render.export(ws)["skipped"] == ids
    path.write_bytes(b"edited outside the session")
    assert render.export(ws, dry_run=True)["actions"][ids[0]] == "conflict"
    with pytest.raises(ValueError, match="conflict"):
        render.export(ws)
    assert path.read_bytes() == b"edited outside the session"
    path.unlink()
    assert render.export(ws)["written"] == ids
    studio["engine"].write_bytes(b"upgraded")
    assert not render.export(ws, dry_run=True)["skipped"]


def test_workspace_and_source_cannot_overlap(studio):
    ws = studio["ws"]
    for bad in [ws.root.parent, ws.root, ws.inbox]:
        with pytest.raises(ValueError):
            index(ws, source=bad)


def test_interrupted_batch_keeps_verified_receipts(studio, monkeypatch):
    from media_studio.photo import verification

    ws, base = studio["ws"], studio["base"]
    ids = studio["generate"](3)
    render.tune(ws, ids, size=(80, 60))
    render.finalize(ws, ids)
    save = verification.save_json

    def interrupt(path, data):
        if path.name == "export_verification.json" and len(data) == 2:
            raise OSError("simulated interruption")
        save(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(verification, "save_json", interrupt)
        with pytest.raises(OSError, match="interruption"):
            render.export(ws)
    assert len(read_json(base / "export_verification.json")) == 1
    assert render.export(ws, dry_run=True)["skipped"] == ids[:1]
    assert render.export(ws)["written"] == ids[1:]
    assert len(read_json(base / "export_verification.json")) == 3
    assert not list((base / "publishing").glob("*.json"))


def test_one_stale_recipe_does_not_revoke_others(studio):
    ws, base = studio["ws"], studio["base"]
    ids = studio["generate"](3)
    render.tune(ws, ids, size=(80, 60))
    render.finalize(ws, ids)
    path = base / "recipes" / (ids[0] + ".pp3")
    path.write_bytes(path.read_bytes().replace(b"Compensation=0", b"Compensation=2"))
    plan = render.export(ws, dry_run=True)
    assert list(plan["invalid"]) == ids[:1]
    assert list(read_json(base / "session.json")["final"]) == ids
    assert render.export(ws)["written"] == ids[1:]
    assert list(read_json(base / "session.json")["final"]) == ids[1:]
    assert not ws.output("photo", ids[0] + ".jpg").exists()


def test_untouched_destination_on_first_export_conflict(studio):
    ws = studio["ws"]
    ids = studio["generate"](2)
    render.tune(ws, ids, size=(80, 60))
    render.finalize(ws, ids)
    existing = ws.output("photo", ids[1] + ".jpg")
    existing.parent.mkdir(exist_ok=True)
    existing.write_bytes(b"unrelated file")
    with pytest.raises(ValueError, match="conflict"):
        render.export(ws)
    assert studio["calls"].count("export") == 0
    assert existing.read_bytes() == b"unrelated file"


def test_selection_and_preview_work_without_engine(studio, monkeypatch):
    ws = studio["ws"]
    ids = studio["generate"](1)
    monkeypatch.setattr(render, "find_tool", lambda _: None)
    assert Path(review_page(ws)["review"]).is_file()
    preview = render.crop_preview(ws, ids[0], [0, 0, 1, 1], angle=-1.1)
    assert Path(preview["comparison"]).is_file()
    with pytest.raises(RuntimeError, match="Missing rawtherapee-cli"):
        render.tune(ws, ids)
    assert not read_json(studio["base"] / "session.json")["final"]


def test_tone_import_uses_approved_versions_and_keeps_omitted_ids(studio):
    from media_studio.photo.decisions import import_decisions

    ws, base = studio["ws"], studio["base"]
    ids = studio["generate"](2)
    source = base / "ballot.json"
    save_json(source, {"selected": ids})
    selection = import_decisions(ws, source)["sha256"]
    for ident in ids:
        render.crop_preview(ws, ident, [0, 0, 1, 1])
    save_json(source, dict(stage="crop_review", selection_sha256=selection,
                           proposals_sha256=digest(base / "crop_proposals.json"),
                           photos=[dict(id=k, choice="original") for k in ids]))
    crop = import_decisions(ws, source)["sha256"]
    drafts = render.tune(ws, ids, size=[80, 60])["drafts_sha256"]
    for number, choice in [(0, "approve"), (1, "approve"), (1, "adjust")]:
        ident = ids[number]
        save_json(source, dict(stage="tone_review", selection_sha256=selection,
                               crop_decisions_sha256=crop, drafts_sha256=drafts,
                               photos=[dict(id=ident, choice=choice,
                                            recipe_sha256=digest(base / "recipes" / (ident + ".pp3")))]))
        decision = import_decisions(ws, source)
        assert decision["approved" if choice == "approve" else "revoked"] == [ident]
    assert list(read_json(base / "session.json")["final"]) == ids[:1]
