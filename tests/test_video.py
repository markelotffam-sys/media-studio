from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
import shutil
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from media_studio.cli import main
from media_studio.common import digest, read_json, run, save_json
from media_studio.config import Workspace
from media_studio.video.analyze import analyze, inspect_clip, load_model, silences, srt_time, windows_font_filter
from media_studio.video.ingest import device_tag, ingest, probe
from media_studio.video.render import color_filter, ranges, render, validate_edit
from media_studio.workspace import init


class VideoTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = Workspace(Path(temp.name) / "编辑 ' batch")
        init(self.ws)
        self.edl = self.ws.work("video", "edl.json")
        self.manifest = self.ws.work("video", "manifest.json")

    def test_metadata_hash_idempotency_and_missing_copy(self):
        first = self.ws.inbox / "1.MOV"
        first.write_bytes(b"first")
        (self.ws.inbox / "dup.mp4").write_bytes(first.read_bytes())
        (self.ws.inbox / "2.MOV").write_bytes(b"second")
        (self.ws.inbox / "ignore.txt").touch()
        meta = {"DateTimeOriginal": "2020:12:30 11:22:33", "Model": "iPhone 13 Pro"}
        with patch("media_studio.video.ingest.probe", side_effect=lambda p: {"tags": {}}), \
                patch("media_studio.video.ingest.exif", return_value=meta):
            plan = ingest(self.ws, dry_run=True)
            self.assertFalse(self.manifest.parent.exists())
            self.assertEqual(len(plan["duplicates"]), 1)
            copied = ingest(self.ws)
            self.assertEqual(copied["copies"], plan["copies"])
            self.assertEqual([c["file"] for c in copied["copies"]],
                             ["20201230_112233_iPhone_001.mov", "20201230_112233_iPhone_002.mov"])
            self.assertFalse(ingest(self.ws)["copies"])
            clip = read_json(self.manifest)["clips"][0]
            path = self.ws.work("video", "clips", clip["file"])
            self.assertEqual(digest(first), clip["sha256"])
            self.assertEqual(path.read_bytes(), first.read_bytes())
            self.assertNotEqual(path.stat().st_ino, first.stat().st_ino)
            path.unlink()
            self.assertEqual(len(ingest(self.ws)["copies"]), 1)
            self.assertTrue(path.exists())

    def test_probe_vfr_and_embedded_cover(self):
        response = {"streams": [
            {"codec_type": "video", "disposition": {"attached_pic": 1}},
            {"codec_type": "video", "index": 1, "r_frame_rate": "30/1", "avg_frame_rate": "28/1",
             "color_transfer": "arib-std-b67", "side_data_list": [{"rotation": 90}]}],
            "format": {"duration": "1.25", "tags": {"MODEL": "Glasses"}}}
        with patch("media_studio.video.ingest.run",
                   return_value=CompletedProcess([], 0, json.dumps(response).encode())):
            info = probe(Path("camera.mov"))
        self.assertEqual(info["video_index"], 1)
        self.assertTrue(info["video"]["vfr"])
        self.assertEqual(info["video"]["rotation"], 90)
        self.assertIsNone(info["audio"])
        self.assertEqual(info["duration"], 1.25)
        self.assertEqual(device_tag(info["tags"]["model"]), "Glasses")
        self.assertEqual(device_tag("SONY ILCE-7"), "SONYILCE7")
        self.assertEqual(device_tag(""), "Camera")

    def test_ffprobe_creation_and_mtime_fallback(self):
        for name in ("a.MTS", "b.mxf"):
            path = self.ws.inbox / name
            path.write_bytes(name.encode())
            os.utime(path, (1600000000, 1600000000))
        with patch("media_studio.video.ingest.probe", side_effect=[
                {"tags": {"creation_time": "2024-01-01T10:00:00Z"}}, {"tags": {}}]), \
                patch("media_studio.video.ingest.exif", return_value={}):
            ingest(self.ws)
        clips = read_json(self.manifest)["clips"]
        self.assertTrue(clips[0]["file"].startswith("202009"))
        local = datetime(2024, 1, 1, 10, tzinfo=timezone.utc).astimezone()
        self.assertEqual(clips[1]["file"], f"{local:%Y%m%d_%H%M%S}_Camera_001.mts")

    def test_external_readonly_source_ingest(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        ext = Path(temp.name).resolve() / "card"
        ext.mkdir()
        clip = ext / "VID_20261215100000.mp4"
        clip.write_bytes(b"video-bytes")
        with patch("media_studio.video.ingest.probe", return_value={"duration": 1.0, "video_index": 0,
                                                                   "video": {}, "audio": None, "tags": {}}), \
                patch("media_studio.video.ingest.exif", return_value={}):
            result = ingest(self.ws, source=ext, device="Glasses")
        self.assertEqual(len(result["copies"]), 1)
        self.assertTrue(result["copies"][0]["file"].endswith("_Glasses_001.mp4"))
        self.assertEqual(list(self.ws.inbox.iterdir()), [])
        self.assertEqual(clip.read_bytes(), b"video-bytes")

    def test_ranges_intersection_and_invalid_input(self):
        self.assertEqual(ranges({"keep_ranges": [[1, 5], [7, 10]],
                                 "cut_ranges": [[0, 2], [3, 4], [5, 8]]}, 10),
                         [(2, 3), (4, 5), (8, 10)])
        self.assertEqual(ranges({"cut_ranges": [[0, 10]]}, 10), [])
        self.assertEqual(ranges({"keep_ranges": []}, 10), [])
        for invalid in ([[-1, 1]], [[1, 1]], [[1, 11]], [[0, 4], [2, 5]], [[0, float("nan")]]):
            with self.assertRaises(ValueError):
                ranges({"cut_ranges": invalid}, 10)

    def test_silences_timestamps_and_local_asr(self):
        self.assertEqual(silences("silence_start: 0.1\nsilence_end: 0.5\nsilence_start: 0.8", 2),
                         [[.1, .5], [.8, 2]])
        self.assertEqual(srt_time(3599.9999), "01:00:00,000")
        warnings = []
        with patch("media_studio.video.analyze.find_spec", return_value=None):
            self.assertIsNone(load_model("base", warnings))
        self.assertTrue(warnings)
        asr = SimpleNamespace(transcribe=lambda *a, **kw: ([SimpleNamespace(
            start=.25, end=.75, text=" test ")], None))
        factory = unittest.mock.Mock(return_value=asr)
        with patch.dict("sys.modules", {"faster_whisper": SimpleNamespace(WhisperModel=factory)}), \
                patch("media_studio.video.analyze.find_spec", return_value=True), \
                patch("media_studio.video.analyze.inspect_clip", return_value={}):
            save_json(self.manifest, {"clips": [
                {"id": i, "file": "foo.mov", "duration": 2, "audio": True} for i in ("a", "b")]})
            analyze(self.ws)
            factory.assert_called_once_with("base", device="cpu", compute_type="int8", local_files_only=True)
            text = self.ws.work("video", "draft.srt").read_text("utf-8")
            self.assertIn("00:00:02,250 --> 00:00:02,750", text)
            old = self.edl.read_bytes()
            proposed = analyze(self.ws, model=None)
            self.assertTrue(proposed["edl"].endswith("edl.proposed.json"))
            self.assertEqual(self.edl.read_bytes(), old)

    def test_windows_font_fallback_skips_drawtext_when_missing(self):
        with patch("media_studio.video.analyze.os.name", "nt"), \
                patch.dict(os.environ, {"WINDIR": str(self.ws.work("missing_win")),
                                        "LOCALAPPDATA": "", "FONTCONFIG_FILE": ""}):
            font, warning = windows_font_filter()
        self.assertIsNone(font)
        self.assertIn("Skipped", warning)
        calls = []

        proxy = self.ws.work("proxy.mp4")
        sheet = self.ws.work("sheet.jpg")

        def fake_run(tool, *args, **kwargs):
            calls.append(args)
            for arg in args:
                if arg in (proxy, sheet):
                    arg.write_bytes(b"ok")
                if isinstance(arg, Path) and arg.name == "%04d.jpg":
                    arg.with_name("0001.jpg").write_bytes(b"ok")
            return CompletedProcess(args, 0, b"frame=1\n", b"[showinfo@sample] pts_time:0\n")

        with patch("media_studio.video.analyze.windows_font_filter", return_value=(None, "no font")), \
                patch("media_studio.video.analyze.run", side_effect=fake_run):
            info = inspect_clip(self.ws.work("clip.mp4"), {"duration": 2.0, "video_index": 0, "audio": False},
                                proxy, sheet)
        self.assertEqual(info["warnings"], ["no font"])
        self.assertNotIn("drawtext=", " ".join(map(str, calls[1])))

    def test_hdr_filter_and_sdr(self):
        for transfer in ("smpte2084", "arib-std-b67"):
            chain = color_filter({"color_transfer": transfer})
            self.assertIn("tonemap=", chain)
            self.assertIn("t=bt709", chain)
        self.assertEqual(color_filter({"color_transfer": None, "color_space": None}), "")

    def test_misspelled_cut_and_bad_transition_rejected(self):
        for edit in ({"clips": [{"id": "x", "cut_range": [[0, 1]]}]},
                     {"clips": [], "transition": "fade"}, {"clips": [], "target": {"fpps": 50}},
                     {"clips": None}, {"clips": [{"id": 2}]}):
            with self.assertRaises(ValueError):
                validate_edit(edit)

    def test_reject_unknown_or_tampered_clips(self):
        save_json(self.manifest, {"clips": [{"id": "a", "file": "../file.mp4"}]})
        save_json(self.edl, {"clips": [{"id": "a"}]})
        with self.assertRaisesRegex(ValueError, "filename"):
            render(self.ws)
        path = self.ws.work("video", "clips", "file.mp4")
        path.parent.mkdir()
        path.write_bytes(b"replacement")
        save_json(self.manifest, {"clips": [{"id": "a", "file": "file.mp4", "sha256": "bad"}]})
        with self.assertRaisesRegex(ValueError, "Changed clip"):
            render(self.ws)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools unavailable")
class RealFFmpegTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.filters = run("ffmpeg", "-hide_banner", "-filters").stdout.decode("utf-8", "replace")
        encoders = run("ffmpeg", "-hide_banner", "-encoders").stdout
        if b"libx264" not in encoders or "drawtext" not in cls.filters:
            raise unittest.SkipTest("Need libx264 and drawtext")

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = Workspace(Path(temp.name) / "混剪 ' A")
        init(self.ws)
        self.edl = self.ws.work("video", "edl.json")

    def create(self, name, size="160x90", fps=24, sound=True, extra=()):
        source = self.ws.inbox / name
        audio = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-c:a", "aac"] if sound else []
        run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={fps}:d=1",
            *audio, "-t", "1", "-g", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p", *extra, source)
        return source

    def cli(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["video", *args, "--workspace", str(self.ws.root)]), 0)
        return json.loads(output.getvalue())

    def test_ingest_analyze_copy_external_and_normalized(self):
        source = self.create("原片.MP4")
        original = digest(source)
        self.assertEqual(len(self.cli("ingest")["copies"]), 1)
        self.cli("analyze", "--no-transcribe")
        edit = read_json(self.edl)
        hints = edit["clips"][0]["analysis"]
        self.assertTrue(hints["silences"])
        for name in ("proxy", "sheet"):
            self.assertGreater(self.ws.work("video", hints[name]).stat().st_size, 100)
        subs = self.ws.work("video", "words.srt")
        subs.write_text("1\n00:00:00,000 --> 00:00:00,500\nHello\n", encoding="utf-8")
        edit["subtitles"] = {"file": subs.name, "mode": "external"}
        edit["clips"][0]["cut_ranges"] = [[0.25, 0.5]]
        save_json(self.edl, edit)
        report = self.cli("render")
        self.assertEqual(report["mode"], "lossless")
        self.assertIn("copy", report["command"])
        self.assertEqual(report["concat"].count("inpoint"), 2)
        self.assertEqual(Path(report["subtitles"]).read_bytes(), subs.read_bytes())
        self.assertTrue(report["validated"])
        normalized = self.cli("render", "--mode", "normalized")
        self.assertEqual(normalized["streams"]["audio"]["channels"], 2)
        self.assertAlmostEqual(normalized["streams"]["duration"], .75, delta=.06)
        self.assertEqual(digest(source), original)
        self.assertTrue(self.ws.output("video", "render_report.json").exists())

    def test_mixed_frame_rate_no_audio_fade_and_burn(self):
        if "subtitles" not in self.filters or "xfade" not in self.filters:
            self.skipTest("xfade and libass required")
        self.create("one.mp4")
        self.create("two.mp4", size="96x128", fps=30, sound=False)
        ingest(self.ws)
        analyze(self.ws, None)
        edit = read_json(self.edl)
        with self.assertRaisesRegex(ValueError, "Incompatible"):
            render(self.ws, "lossless")
        report = render(self.ws)
        self.assertEqual(report["mode"], "normalized")
        self.assertAlmostEqual(report["streams"]["duration"], 2, delta=.09)
        edit["transition"] = {"type": "fade", "duration": 0.25}
        edit["target"] = {"width": 192, "height": 108, "fps": "24/1"}
        subs = self.ws.work("video", "台词 ' A.srt")
        subs.write_text("1\n00:00:00,200 --> 00:00:01,500\nHello\n", encoding="utf-8")
        edit["subtitles"] = {"mode": "burn", "file": subs.name}
        save_json(self.edl, edit)
        report = render(self.ws)
        self.assertAlmostEqual(report["streams"]["duration"], 1.75, delta=.09)
        self.assertEqual(report["streams"]["video"]["width"], 192)
        self.assertEqual(report["streams"]["audio"]["sample_rate"], "48000")
        self.assertIn("xfade", report["filter_graph"])
        self.assertIn("subtitles=", report["filter_graph"])

    def test_fractional_fps_hevc_prores(self):
        encoders = run("ffmpeg", "-hide_banner", "-encoders").stdout
        if b"libx265" not in encoders or b"prores_ks" not in encoders:
            self.skipTest("HEVC and ProRes encoders required")
        self.create("fractional.mp4", fps="30000/1001", sound=False)
        ingest(self.ws)
        analyze(self.ws, None)
        edit = read_json(self.edl)
        for codec, expected in (("h265", "hevc"), ("prores", "prores")):
            edit["target"] = {"codec": codec}
            save_json(self.edl, edit)
            video = render(self.ws)["streams"]["video"]
            self.assertEqual(video["fps"], "30000/1001")
            self.assertEqual(video["codec_name"], expected)
            self.assertIn("10le", video["pix_fmt"])

    def test_hdr_to_rec709(self):
        if "zscale" not in self.filters or "tonemap" not in self.filters:
            self.skipTest("HDR filters unavailable")
        self.create("hdr.mp4", sound=False, extra=[
            "-vf", "setparams=colorspace=bt2020nc:color_trc=arib-std-b67:color_primaries=bt2020"])
        ingest(self.ws)
        analyze(self.ws, None)
        report = render(self.ws, "normalized")
        self.assertEqual(report["streams"]["video"]["color_transfer"], "bt709")
        self.assertIn("tonemap", report["filter_graph"])
