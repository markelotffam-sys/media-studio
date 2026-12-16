from io import BytesIO
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from media_studio.common import exif, read_json, save_json
from media_studio.config import Workspace
from media_studio.photo import pp3
from media_studio.photo.index import burst_groups, catalog, embedded, index, make_preview, pairs, recommend
from media_studio.photo.render import crop_preview, develop, export, finalize, tune
from media_studio.photo.review import review_page
from media_studio.workspace import init

try:
    from PIL import Image
except ImportError:
    Image = None


class PhotoTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = Workspace(Path(temp.name))
        init(self.ws)
        self.raw = self.ws.inbox / "IMG.ARW"
        self.raw.write_bytes(b"original raw")
        self.session = self.ws.work("photo", "session.json")

    def plain_index(self):
        with patch("media_studio.photo.index.find_tool", return_value=None):
            index(self.ws)
        return next(iter(catalog(self.ws)))

    def test_unique_pair_and_ambiguous_timestamp(self):
        items = {Path(name): {"time": time} for name, time in (
            ("x.JPG", "1"), ("X.dNg", "0"), ("cam.ARW", "2"), ("other.jpeg", "2"),
            ("a.raf", "3"), ("b.cr3", "3"), ("c.jpg", "3"), ("dir/y.jpg", "3"))}
        result = list(pairs(items))
        self.assertIn((Path("X.dNg"), Path("x.JPG")), result)
        self.assertIn((Path("cam.ARW"), Path("other.jpeg")), result)
        self.assertIn((None, Path("dir/y.jpg")), result)
        self.assertIn((Path("a.raf"), None), result)
        self.assertEqual(len(result), 6)

    def test_grouping_unknown_and_camera_change(self):
        rows = [{"taken": f"2026-05-07T10:00:0{n}", "exif": {"Model": m}}
                for n, m in [(0, "A"), (2, "A"), (5, "A"), (6, "B")]]
        rows.append({"taken": None, "exif": {}})
        burst_groups(rows)
        self.assertEqual([r["burst_group_id"] for r in rows], [1, 1, 2, 3, 4])

    def test_no_exiftool_or_jpg_does_not_invent_preview(self):
        ident = self.plain_index()
        row = catalog(self.ws)[ident]
        self.assertEqual(row["status"], "raw_only")
        self.assertIsNone(row["preview"])
        self.assertIsNone(row["raw_size"])
        self.assertTrue(Path(review_page(self.ws)["review"]).is_file())
        with patch("media_studio.photo.render.find_tool", return_value=str(self.raw)), \
                patch("media_studio.photo.render.develop", side_effect=RuntimeError("invalid RAW")), \
                self.assertRaisesRegex(ValueError, "dimensions"):
            tune(self.ws, [ident], crop=(0, 0, 1, 1))

    def test_exiftool_json_and_binary_preview_fallback(self):
        def tool(args, **kwargs):
            self.assertEqual(args[0], "exiftool")
            self.assertEqual(args[-1], str(self.raw))
            if "-j" in args:
                self.assertIn("-n", args)
                output = json.dumps([{"FNumber": 2.8}]).encode()
            else:
                self.assertIn("-b", args)
                output = b"\xff\xd8preview" if "-PreviewImage" in args else b""
            return CompletedProcess(args, 0, output, b"")
        with patch("shutil.which", side_effect=lambda name: name), \
                patch("subprocess.run", side_effect=tool) as mock:
            self.assertEqual(exif(self.raw)["FNumber"], 2.8)
            self.assertEqual(embedded(self.raw), b"\xff\xd8preview")
            self.assertEqual(mock.call_count, 3)

    def test_exiftool_nonzero(self):
        with patch("shutil.which", return_value="exiftool"), \
                patch("subprocess.run", return_value=CompletedProcess([], 1, b"", b"bad metadata")):
            with self.assertRaisesRegex(RuntimeError, "bad metadata"):
                exif(self.raw)

    @unittest.skipUnless(Image, "Pillow is optional")
    def test_paired_jpg_priority_raw_fallback_and_review(self):
        jpg = self.ws.inbox / "img.JPG"
        Image.new("RGB", (1800, 1200), "white").save(jpg)
        (self.ws.inbox / "raw_only.nef").touch()
        (self.ws.inbox / "jpg_only.jpeg").write_bytes(jpg.read_bytes())
        preview = BytesIO()
        Image.new("RGB", (36, 24), "black").save(preview, format="JPEG")
        meta = {"FocalLength": 50, "FNumber": 2.8, "ISO": 100, "ExposureTime": 0.01,
                "ImageWidth": 6000, "ImageHeight": 4000, "Orientation": 6}
        with patch("media_studio.photo.index.exif", return_value=meta), \
                patch("media_studio.photo.index.embedded", return_value=preview.getvalue()) as extract:
            index(self.ws)
        extract.assert_called_once_with(self.ws.inbox / "raw_only.nef")
        rows = {r["status"]: r for r in catalog(self.ws).values()}
        self.assertEqual(set(rows), {"paired", "raw_only", "jpg_only"})
        self.assertEqual(rows["paired"]["raw_size"], [4000, 6000])
        self.assertEqual(rows["raw_only"]["quality"]["blacks"], 1)
        pair = rows["paired"]
        self.assertEqual(pair["quality"]["highlights"], 1)
        self.assertEqual(pair["recommendation"], "reject")
        with Image.open(self.ws.work("photo", pair["preview"])) as image:
            self.assertEqual(max(image.size), 1280)
        page = Path(review_page(self.ws)["review"]).read_text("utf-8")
        self.assertEqual(page.count("data:image/jpeg;base64,"), 3)
        self.assertIn("ISO 100", page)
        self.assertIn("selection.json", page)
        self.assertIn("50mm", page)
        with self.assertRaisesRegex(ValueError, "JPG-only"):
            tune(self.ws, [rows["jpg_only"]["id"]])
        output = crop_preview(self.ws, pair["id"], [0.1, 0.1, 0.8, 0.8], 1.5, "1:1")
        with Image.open(output["comparison"]) as image:
            self.assertEqual(image.width, 2572)

    @unittest.skipUnless(Image, "Pillow is optional")
    def test_pillow_only_scoring(self):
        out = BytesIO()
        Image.new("RGB", (50, 40), "black").save(out, format="JPEG")
        with patch.dict("sys.modules", {"cv2": None}):
            stats = make_preview(out.getvalue(), self.ws.work("test.jpg"))
        self.assertEqual(stats, {"sharpness": 0.0, "blacks": 1.0, "highlights": 0.0})
        self.assertEqual(recommend(dict(stats, blacks=0, sharpness=90))[0], "keep")

    def test_no_image_backend(self):
        with patch.dict("sys.modules", {"PIL": None, "cv2": None}):
            with self.assertRaisesRegex(RuntimeError, "Pillow"):
                make_preview(b"bad", self.ws.work("missing.jpg"))

    def test_selection_import_no_automatic_approval_html_escape(self):
        ident = self.plain_index()
        photos = self.ws.work("photo", "photo_index.json")
        info = read_json(photos)
        info["photos"][0]["reasons"] = ["<script>bad()</script>"]
        save_json(photos, info)
        selection = self.ws.work("selection.json")
        save_json(selection, {"selected": [ident, ident], "final": {ident: True}})
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            review_page(self.ws, selection)
        self.assertEqual(read_json(self.session)["selected"], [])
        save_json(selection, {"selected": [ident], "final": {ident: True}})
        page = Path(review_page(self.ws, selection)["review"]).read_text("utf-8")
        self.assertIn(" checked", page)
        self.assertNotIn("<script>bad()", page)
        self.assertEqual(read_json(self.session)["selected"], [ident])
        self.assertEqual(read_json(self.session)["final"], {})
        self.assertEqual(export(self.ws)["outputs"], [])
        save_json(selection, {"selected": ["unknown"]})
        with self.assertRaises(ValueError):
            review_page(self.ws, selection)

    def test_pp3_case_roundtrip_and_preserve_other_keys(self):
        path = self.ws.work("recipe.pp3")
        profile = pp3.load()
        profile["Exposure"]["OtherKey"] = "100%"
        pp3.update(profile, crop=[.1, .1, .8, .8], angle=1.2, ratio="1:1", size=[6000, 4000],
                   exposure=0.5, highlights=40, shadows=10, contrast=-5, tint=1.1,
                   temperature=5000, lens=True, vignette=20)
        pp3.save(profile, path)
        result = pp3.load(path)
        self.assertEqual(result["White Balance"]["Setting"], "Custom")
        self.assertEqual(result["White Balance"]["Green"], "1.1")
        self.assertEqual(result["Rotation"]["Degree"], "1.2")
        self.assertEqual(result["LensProfile"]["LcMode"], "lfauto")
        self.assertEqual(result["Vignetting Correction"]["Amount"], "20")
        self.assertEqual(result["Exposure"]["OtherKey"], "100%")
        self.assertIn("HighlightCompr=40", path.read_text("utf-8"))
        self.assertEqual([result.getint("Crop", key) for key in "XYWH"], [1400, 400, 3200, 3200])

    def test_invalid_pp3_and_crops(self):
        for rect in ([0, 0, 0, 1], [-1, 0, 1, 1], [.5, .5, .6, .3], [0, 0, .0001, 1]):
            with self.assertRaises(ValueError):
                pp3.box(rect, [100, 100])
        with self.assertRaises(ValueError):
            pp3.update(pp3.load(), contrast=500)
        with self.assertRaises(ValueError):
            pp3.box([0, 0, 1, 1], [100, 100], "-1:1")

    def engine(self, args, **kwargs):
        self.assertEqual(args[0], "rawtherapee-cli")
        self.assertEqual(args[-2:], ["-c", str(self.raw)])
        profile = pp3.load(Path(args[args.index("-p") + 1]))
        output = Path(args[args.index("-o") + 1])
        self.assertNotIn(self.ws.inbox, output.parents)
        self.assertEqual(profile.getint("MetaData", "Mode"), 0)
        self.assertEqual(profile.getboolean("Resize", "Enabled"), "tuned" in output.parts)
        if "tuned" in output.parts:
            self.assertEqual(profile.getint("Resize", "Width"), 1600)
            self.assertEqual(profile.getint("Resize", "Height"), 1600)
        if output.suffix == ".jpg":
            self.assertIn("-j95", args)
        else:
            self.assertEqual(output.suffix, ".tif")
            self.assertIn("-b16", args)
            self.assertIn("-t", args)
        mode = "I;16" if output.suffix == ".tif" else "RGB"
        Image.new(mode, (300, 200)).save(output)
        return CompletedProcess(args, 0, b"", b"")

    @patch("media_studio.photo.render.engine_info", return_value={"version": "test"})
    def test_tune_finalize_export_jpg_tiff_and_revoke(self, engine_info):
        ident = self.plain_index()
        with patch("shutil.which", side_effect=lambda name: name), \
                patch("subprocess.run", side_effect=self.engine) as mock:
            with self.assertRaisesRegex(ValueError, "tune"):
                finalize(self.ws, [ident])
            result = tune(self.ws, [ident], size=[600, 400], crop=[0, 0, .5, .5], exposure=1)
            self.assertTrue(Path(result["comparisons"][0]).is_file())
            self.assertFalse(export(self.ws)["outputs"])
            finalize(self.ws, [ident])
            self.assertEqual(len(export(self.ws, dry_run=True)["outputs"]), 1)
            self.assertEqual(mock.call_count, 1)
            for kind in ("jpg", "tiff"):
                output = Path(export(self.ws, kind)["outputs"][0])
                self.assertEqual(output.suffix, "." + kind)
                with Image.open(output) as im:
                    self.assertEqual(im.size, (300, 200))
                    self.assertEqual(im.format, "JPEG" if kind == "jpg" else "TIFF")
                recipe = output.with_suffix(".pp3")
                self.assertEqual(recipe.read_bytes(), self.ws.work("photo", "recipes", recipe.name).read_bytes())
                self.assertFalse(pp3.load(recipe).getboolean("Resize", "Enabled"))
            tune(self.ws, [ident], contrast=1)
            self.assertFalse(export(self.ws)["outputs"])
            self.assertEqual(mock.call_count, 4)
        self.assertEqual(self.raw.read_bytes(), b"original raw")

    @patch("media_studio.photo.render.engine_info", return_value={"version": "test"})
    def test_stale_recipe_and_raw_fail_closed(self, engine_info):
        ident = self.plain_index()
        with patch("shutil.which", side_effect=lambda name: name), patch("subprocess.run", side_effect=self.engine):
            tune(self.ws, [ident])
            finalize(self.ws, [ident])
        recipe = self.ws.work("photo", "recipes", ident + ".pp3")
        recipe.write_bytes(recipe.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "Draft changed"):
            export(self.ws)
        self.assertNotIn(ident, read_json(self.session)["final"])
        recipe.write_bytes(recipe.read_bytes()[:-1])
        finalize(self.ws, [ident])
        self.raw.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "RAW has changed"):
            export(self.ws)

    def test_engine_failure_and_missing_output(self):
        output = self.ws.output("existing.jpg")
        output.write_bytes(b"retain")
        with patch("media_studio.photo.render.run", side_effect=RuntimeError("engine failed")):
            with self.assertRaisesRegex(RuntimeError, "engine failed"):
                develop(self.raw, self.ws.work("x.pp3"), output, "jpg")
        with patch("media_studio.photo.render.run"):
            with self.assertRaisesRegex(RuntimeError, "no image"):
                develop(self.raw, self.ws.work("x.pp3"), output, "jpg")
        self.assertEqual(output.read_bytes(), b"retain")

    def test_render_uses_an_atomic_sibling_for_windows_permissions(self):
        target = self.ws.output("photo", "picture.jpg")
        target.parent.mkdir()
        target.write_bytes(b"old")

        def engine(*args):
            scratch = Path(args[args.index("-o") + 1])
            self.assertEqual(scratch.parent, target.parent)
            self.assertNotEqual(scratch, target)
            self.assertIn("-Y", args)
            self.assertEqual(scratch.read_bytes(), b"")
            scratch.write_bytes(b"new")
            self.assertEqual(target.read_bytes(), b"old")

        with patch("media_studio.photo.render.run", side_effect=engine):
            develop(self.raw, self.ws.work("x.pp3"), target, "jpg")
        self.assertEqual(target.read_bytes(), b"new")
        self.assertEqual(list(target.parent.iterdir()), [target])

    @unittest.skipUnless(Image, "Pillow is optional")
    def test_rotation_in_preview_and_pp3_both_counterclockwise_positive(self):
        # The bright dot starts right of centre, so it must move UP for +30 degrees.
        image = Image.new("RGB", (200, 200))
        image.paste("white", (150, 90, 170, 110))
        image.save(self.raw.with_suffix(".JPG"))
        ident = self.plain_index()
        for angle, expected_y in [(30, 70), (-30, 130)]:
            result = crop_preview(self.ws, ident, (0, 0, 1, 1), angle)
            with Image.open(result["comparison"]) as panel:
                self.assertGreater(panel.getpixel((212 + 152, expected_y))[0], 230)
                self.assertLess(panel.getpixel((212 + 152, 200 - expected_y))[0], 25)
            profile = pp3.load()
            pp3.update(profile, angle=angle)
            self.assertEqual(profile.getfloat("Rotation", "Degree"), angle)

    @unittest.skipUnless(Image, "Pillow is optional")
    def test_crop_uses_oriented_engine_dimensions_and_invalidates_cache(self):
        meta = {"ImageWidth": 7424, "ImageHeight": 4924, "Orientation": 8}
        with patch("media_studio.photo.index.exif", return_value=meta), \
                patch("media_studio.photo.index.embedded", return_value=None):
            index(self.ws)
        ident = next(iter(catalog(self.ws)))
        engine = self.ws.work("engine")
        engine.write_bytes(b"v1")
        probes = []

        def fake_develop(raw, profile, output, kind):
            recipe = pp3.load(profile)
            if not recipe.getboolean("Resize", "Enabled"):
                self.assertFalse(recipe.getboolean("Crop", "Enabled"))
                probes.append(raw)
            output.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (492, 738)).save(output)

        with patch("media_studio.photo.render.find_tool", return_value=str(engine)), \
                patch("media_studio.photo.render.develop", side_effect=fake_develop):
            tune(self.ws, [ident], exposure=0.1)
            self.assertFalse(probes)
            for _ in range(2):
                result = tune(self.ws, [ident], crop=(0, 0, .5, .5))
                self.assertEqual(result["measured_sizes"][ident], [492, 738])
                p = pp3.load(self.ws.work("photo", "recipes", ident + ".pp3"))
                self.assertEqual([p.getint("Crop", k) for k in "WH"], [246, 369])
            self.assertEqual(len(probes), 1)
            engine.write_bytes(b"version two")
            tune(self.ws, [ident], ratio="1:1")
            self.assertEqual(len(probes), 2)
            tune(self.ws, [ident], size=(410, 610), crop=(0, 0, 1, 1))
            p = pp3.load(self.ws.work("photo", "recipes", ident + ".pp3"))
            self.assertEqual([p.getint("Crop", k) for k in "WH"], [410, 610])
            self.assertEqual(len(probes), 2)

    def test_subsecond_order_and_review_groups(self):
        other = self.ws.inbox / "XYZ.ARW"
        other.touch()
        (self.ws.inbox / "single.ARW").touch()
        times = {"XYZ": "01.10", "IMG": "01.80", "single": "03.81"}

        def metadata(path):
            return {"SubSecDateTimeOriginal": "2026:01:01 10:00:" + times[path.stem],
                    "DateTimeOriginal": "2026:01:01 10:00:01", "ShutterCount": 200}

        with patch("media_studio.photo.index.exif", side_effect=metadata), \
                patch("media_studio.photo.index.embedded", return_value=None):
            index(self.ws)
        rows = list(catalog(self.ws).values())
        self.assertEqual([r["raw"] for r in rows], ["XYZ.ARW", "IMG.ARW", "single.ARW"])
        self.assertEqual([r["burst_group_id"] for r in rows], [1, 1, 2])
        html = Path(review_page(self.ws)["review"]).read_text("utf-8")
        self.assertIn("快门序号 200", html)
        self.assertIn("连续画面 001", html)
        self.assertIn("<h2>单张", html)
        self.assertIn('id="reference"', html)
        self.assertIn('id="search"', html)

    @patch("media_studio.photo.render.engine_info", return_value={"version": "test"})
    def test_external_readonly_source_workflow_and_clean_safety(self, engine_info):
        from media_studio.cli import main
        from media_studio.workspace import clean

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        album = Path(temp.name).resolve() / "trip"
        album.mkdir()
        ext_raw = album / "DSC0001.ARW"
        ext_raw.write_bytes(b"external raw bytes")
        self.raw.unlink()

        with patch("media_studio.photo.index.find_tool", return_value=None):
            self.assertEqual(main(["photo", "index", "--workspace", str(self.ws.root),
                                   "--source", str(album)]), 0)
        ident = next(iter(catalog(self.ws)))
        self.assertEqual(read_json(self.ws.work("photo", "photo_index.json"))["source_root"], str(album))

        def ext_engine(args, **kwargs):
            self.assertEqual(args[-2:], ["-c", str(ext_raw)])
            Image.new("RGB", (60, 40)).save(Path(args[args.index("-o") + 1]))
            return CompletedProcess(args, 0, b"", b"")

        with patch("shutil.which", side_effect=lambda name: name), \
                patch("subprocess.run", side_effect=ext_engine):
            tune(self.ws, [ident], size=[60, 40], exposure=0.4)
            finalize(self.ws, [ident])
            outputs = export(self.ws, "jpg")["outputs"]
        self.assertEqual(len(outputs), 1)
        with Image.open(outputs[0]) as im:
            self.assertEqual(im.size, (60, 40))

        clean(self.ws, "all", True)
        self.assertTrue(ext_raw.is_file())
        self.assertEqual(ext_raw.read_bytes(), b"external raw bytes")

    def test_external_source_validation_and_session_reset(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        other = Path(temp.name).resolve() / "other"
        other.mkdir()
        (other / "IMG_2.CR3").write_bytes(b"second shoot")

        ident = self.plain_index()
        save_json(self.session, {"selected": [ident], "final": {ident: {"raw": "x", "recipe": "y"}}})
        with patch("media_studio.photo.index.find_tool", return_value=None):
            result = index(self.ws, source=other)
        self.assertTrue(any("Reset photo session" in w for w in result["warnings"]))
        self.assertEqual(read_json(self.session), {"selected": [], "final": {}})

        for bad in (self.ws.work(), self.ws.output(), Path(temp.name) / "missing"):
            with self.assertRaises(ValueError):
                index(self.ws, source=bad)
        with patch("media_studio.config.is_link", side_effect=lambda p: p == other):
            with self.assertRaisesRegex(ValueError, "Linked"):
                index(self.ws, source=other)

    def test_exif_batch_chunking_and_fallback(self):
        from media_studio.common import exif_batch

        second = self.ws.inbox / "IMG2.ARW"
        second.write_bytes(b"second raw")
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            if "-@" in args:
                self.assertEqual(args[0], "exiftool")
                return CompletedProcess(args, 0, json.dumps([{"SourceFile": str(self.raw), "ISO": 200}]).encode(), b"")
            return CompletedProcess(args, 0, json.dumps([{"ISO": 400}]).encode(), b"")

        with patch("shutil.which", return_value="exiftool"), \
                patch("subprocess.run", side_effect=runner):
            meta, errors = exif_batch([self.raw, second], chunk_size=10)
        self.assertEqual(errors, {})
        self.assertEqual(meta[self.raw]["ISO"], 200)
        self.assertEqual(meta[second]["ISO"], 400)
        self.assertEqual(len(calls), 2)

    @unittest.skipUnless(Image, "Pillow is optional")
    def test_review_page_links_previews_when_large_album(self):
        from media_studio.photo.review import INLINE_PREVIEW_LIMIT

        self.raw.unlink()
        preview_bytes = BytesIO()
        Image.new("RGB", (32, 24), "white").save(preview_bytes, format="JPEG")
        payload = preview_bytes.getvalue()
        for n in range(INLINE_PREVIEW_LIMIT + 1):
            (self.ws.inbox / f"DSC_{n:04d}.JPG").write_bytes(payload)

        with patch("media_studio.photo.index.find_tool", return_value=None):
            index(self.ws)
        result = review_page(self.ws)
        self.assertFalse(result["embedded_previews"])
        page = Path(result["review"]).read_text("utf-8")
        self.assertEqual(page.count("data:image/jpeg;base64,"), 0)
        self.assertEqual(page.count('src="previews/'), INLINE_PREVIEW_LIMIT + 1)
        self.assertIn("data-filter=\"keep\"", page)
