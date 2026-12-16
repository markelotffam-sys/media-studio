import json
import re
import subprocess
from array import array
from contextlib import redirect_stdout
from fractions import Fraction
from io import StringIO
from pathlib import Path
import shutil
from statistics import pstdev
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from media_studio.cli import main
from media_studio.common import digest, read_json, run, save_json, timestamp
from media_studio.config import Workspace
from media_studio.video.analyze import analyze, sheet_step
from media_studio.video.ingest import capture_time, device_tag, ingest
from media_studio.video.privacy import blur_graph, rectangle
from media_studio.video.render import render, validate_edit
from media_studio.video.review import merge_selection
from media_studio.video.timing import frame_plan, join_durations
from media_studio.workspace import init


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = Workspace(Path(temp.name) / "审片 ' test")
        init(self.ws)
        self.base = self.ws.work("video")
        self.edl = self.base / "edl.json"

    def cli(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["video", *args, "--workspace", str(self.ws.root)]), 0)
        return json.loads(output.getvalue())

    def test_device_override_and_time_provenance(self):
        source = self.ws.inbox / "VID_20240506123045.MOV"
        source.write_bytes(b"camera")
        raw = "2024-05-06T04:30:45.000Z"
        with patch("media_studio.video.ingest.probe", return_value={"tags": {"creation_time": raw}}), \
                patch("media_studio.video.ingest.exif", return_value={"Model": "iPhone",
                      "CreateDate": "2024:05:06 04:30:45"}):
            self.cli("ingest", "--device", "Cam_2")
        clip = read_json(self.base / "manifest.json")["clips"][0]
        self.assertEqual(clip["device"], "Cam_2")
        self.assertIn("_Cam_2_", clip["file"])
        self.assertEqual(clip["creation_time_raw"], raw)
        self.assertEqual(clip["filename_time"], "2024-05-06T12:30:45")
        self.assertEqual(clip["time_source"], "creation_time")
        self.assertEqual(clip["taken_local"], timestamp("2024-05-06T12:30:45+08:00").isoformat())
        self.assertEqual(capture_time(source, {}, {})[1]["time_source"], "filename")
        self.assertEqual(device_tag("unknown model"), "Camera")
        with self.assertRaises(ValueError):
            ingest(self.ws, device="../cam")

    def test_filter_fields_fail_closed(self):
        valid = [[0, 0, 0, .5, .5], [1, .5, .5, 1, 1]]
        for bad in ({"filters": []}, {"privacy": True}, {"analysis": {"mask": []}},
                    {"mute_ranges": [[1, 0]]}, {"mute_ranges": [[0, True]]},
                    {"blur_regions": [{"keyframes": valid, "filter": "blur"}]},
                    {"blur_regions": [{"keyframes": valid[::-1]}]},
                    {"blur_regions": [{"keyframes": [[0, 0, .1, 1.1, .6], valid[1]]}]},
                    {"blur_regions": [{"keyframes": [[0, 0, .1, 1, .1], valid[1]]}]},
                    {"blur_regions": [{"keyframes": [valid[0]]}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_edit({"clips": [{"id": "x", **bad}]})
        for bad in ({"edges": {"in": 1}}, {"edges": {"outro": -1}},
                    {"transitions": [{"type": "zoom"}]}, {"video_filters": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_edit({"clips": [{"id": "x"}], **bad})
        with self.assertRaises(ValueError):
            join_durations({"transitions": [{"type": "cut"}]}, 3)
        self.base.mkdir()
        self.edl.write_text('{"clips":[{"id":"x","mute_ranges":[[0,1]],"mute_ranges":[]}]}', "utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate field"):
            render(self.ws)

    def test_interpolation_and_fractional_sample_boundaries(self):
        self.assertEqual(rectangle([[1, 0, 0, .5, .5], [2, .5, .5, 1, 1]], 1.5, 202, 104),
                         (50, 26, 102, 52))
        fps = Fraction(30000, 1001)
        parts = [(None, None, .02, 1.07)] * 100
        plan = frame_plan(parts, fps, [.15] * 99, {})
        self.assertEqual(plan["audio_samples"], round(plan["video_frames"] * 48000 / fps))
        self.assertEqual(plan["audio_samples"], sum(s["samples"] - s["overlap_samples"]
                                                     for s in plan["segments"]))
        self.assertGreater(sheet_step(600), sheet_step(5))
        self.assertEqual(join_durations({"transition": {"type": "cut", "duration": .3}}, 2), [0])

    def test_schema_and_partial_decisions(self):
        import jsonschema
        schema = read_json(Path(__file__).resolve().parents[1] /
                           "skills/video-ingest-edit/references/edl.schema.json")
        edit = {"clips": [{"id": "a"*16, "mute_ranges": [[1, 2]],
                           "blur_regions": [{"keyframes": [[1, 0, 0, .5, .5], [2, .5, .5, 1, 1]]}]}],
                "edges": {"intro": .5}, "transitions": []}
        jsonschema.validate(edit, schema)
        edit["clips"][0]["blur_regions"][0]["keyframes"][1][3] = 10
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(edit, schema)
        identity = {"version": 1, "edl_sha256": "edl", "segments": ["one", "two"],
                    "subtitles_sha256": None, "preview_sha256": "preview"}
        state = {**identity, "confirmed": ["one"]}
        ids = identity["segments"]
        incoming = {**identity, "confirmed": ["two"]}
        self.assertEqual(merge_selection(state, incoming, ids), set(ids))
        self.assertEqual(merge_selection(state, {**incoming, "pending": ["one"]}, ids), {"two"})
        for change in ({"confirmed": ["x"]}, {"pending": ["two"]}, {"segments": ids[::-1]},
                       {"edl_sha256": "changed"}, {"confirmed": ["one", "one"]}):
            with self.assertRaises(ValueError):
                merge_selection(state, {**incoming, **change}, ids)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_review_export_partial_import_and_stale_guards(self):
        item = self.make_clip()
        analyze(self.ws, None)
        item.update(cut_ranges=[[.9, 1.2]], mute_ranges=[[.1, .3]],
                    blur_regions=[{"kind": "</script><script>bad()</script>",
                                   "keyframes": [[1, .1, .1, .4, .6], [2, .4, .4, .9, .8]]}])
        edit = {"clips": [item], "edges": {"outro": .3}, "transitions": [{"type": "fade"}]}
        save_json(self.edl, edit)
        original = digest(self.edl)
        page = self.cli("review-page")
        self.assertEqual(page["edl_sha256"], original)
        html = Path(page["review"]).read_text("utf-8")
        self.assertNotIn("<script>bad()", html)
        self.assertGreater(Path(page["preview"]).stat().st_size, 1000)
        self.assertFalse(self.ws.output("video").exists())
        data = json.loads(re.search(r'<script id="review-data" type="application/json">(.*?)</script>',
                                    html).group(1))
        self.assertTrue(data["proxies"])
        state = data["state"]
        self.assertEqual(state, read_json(Path(page["confirmation"])))
        self.assertEqual([s["keep"] for s in state["segments"]], [True, False, True])
        selection = self.base / "download.json"
        first, second, last = state.pop("pending")
        save_json(selection, {**state, "confirmed": [first]})
        with patch("media_studio.video.review.preview", side_effect=AssertionError("cache missed")):
            self.assertEqual(self.cli("review-page", "--selection", str(selection))["pending"], [second, last])
            self.assertEqual(self.cli("review-page")["confirmed"], [first])
            save_json(selection, {**state, "confirmed": [last]})
            self.assertEqual(self.cli("review-page", "--selection", str(selection))["confirmed"], [first, last])
        self.assertEqual(digest(self.edl), original)
        from media_studio.video.review import review_page
        saved = digest(Path(page["confirmation"]))
        for change in ({"edl_sha256": "wrong"}, {"segments": state["segments"][::-1]}):
            save_json(selection, {**state, **change})
            with self.assertRaises(ValueError):
                review_page(self.ws, selection)
            self.assertEqual(digest(Path(page["confirmation"])), saved)
        save_json(selection, {**state, "confirmed": [last]})
        item["cut_ranges"] = [[1, 1.1]]
        save_json(self.edl, edit)
        with self.assertRaisesRegex(ValueError, "Stale"):
            review_page(self.ws, selection)
        refreshed = review_page(self.ws)
        self.assertEqual(refreshed["confirmed"], [])
        self.assertTrue(refreshed["warnings"])
        Path(page["preview"]).write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "Stale"):
            review_page(self.ws, selection)

    @unittest.skipUnless(shutil.which("node"), "Node.js required for offline browser script check")
    def test_review_javascript_download(self):
        from importlib.resources import files
        html = files("media_studio.video").joinpath("review.html").read_text(encoding="utf-8")
        script = html.split("<script>")[1].split("</script>")[0]
        harness = """
        const ids = {};
        let downloaded;
        function element(){
          return {children:[],style:{},classList:{toggle(){}},currentTime:0,
            appendChild(c){this.children.push(c);},click(){downloaded=this.download;}};
        }
        globalThis.document = {createElement:element,getElementById:id=>ids[id]??=element()};
        document.getElementById('progress').firstElementChild = element();
        document.getElementById('review-data').textContent = JSON.stringify({
          state:{edl_sha256:'abc',confirmed:[],pending:['s1','s2'],segments:[
            {id:'s1',keep:true,start:0,end:1,at:0,until:1,marks:[]},
            {id:'s2',keep:false,start:1,end:2}]},
          size:[100,200],fps:25,seconds:1,proxies:{},edges:{},subtitle:'none'});
        let saved;
        URL.createObjectURL = b => {saved=b;return 'blob:local';};
        globalThis.setTimeout = () => {};
        """
        assertions = """
        rows[0].box.checked = true;
        el('export').onclick();
        if(downloaded !== 'video-confirmation.json') throw Error('missing download');
        saved.text().then(s=>console.log(s));
        """
        result = subprocess.run([shutil.which("node"), "-"], input=(harness+script+assertions).encode(),
                                capture_output=True, check=True)
        download = json.loads(result.stdout)
        self.assertEqual(download["confirmed"], ["s1"])
        self.assertEqual(download["pending"], ["s2"])
        self.assertEqual(download["edl_sha256"], "abc")

    def make_clip(self, seconds=3, fps=24, size="192x112"):
        source = self.ws.inbox / "sample.mp4"
        run("ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            f"nullsrc=size={size}:rate={fps}:d={seconds},"
            "geq=lum='if(mod(floor(X/4)+floor(Y/4),2),230,20)':cb=128:cr=128",
            "-f", "lavfi", "-i", f"sine=frequency=713:sample_rate=48000:d={seconds}",
            "-c:v", "libx264", "-c:a", "aac", "-pix_fmt", "yuv420p", "-shortest", source)
        ingest(self.ws)
        self.clip = read_json(self.base / "manifest.json")["clips"][0]
        return {"id": self.clip["id"]}

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_real_multi_sheet_endpoints_and_portrait(self):
        from PIL import Image
        self.make_clip(12, 10, "96x160")
        index = read_json(Path(analyze(self.ws, None)["sheets"]))
        pages = index["sheets"]
        self.assertEqual(len(pages), 2)
        self.assertEqual(len(pages[0]["timestamps"]), 20)
        self.assertEqual(pages[0]["start"], 0)
        self.assertAlmostEqual(pages[-1]["end"], 11.9)
        self.assertLess(pages[0]["end"], pages[1]["start"])
        for page in pages:
            with Image.open(self.base / "analysis" / page["file"]) as image:
                self.assertEqual(image.size, (1608, 806))
                # A 3:5 picture fills 120 pixels of a 320x200 cell.
                self.assertLess(max(image.crop((0, 20, 90, 100)).convert("L").getdata()), 10)
                self.assertGreater(pstdev(image.crop((102, 20, 218, 100)).convert("L").getdata()), 50)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_real_moving_mask_and_mute_after_trim(self):
        item = self.make_clip()
        item.update(keep_ranges=[[.5, 2.5]], mute_ranges=[[1.1, 1.6]],
                    blur_regions=[{"keyframes": [[.75, 0, .2, .4, .8], [2.25, .6, .2, 1, .8]]}])
        save_json(self.edl, {"clips": [item]})
        with self.assertRaisesRegex(ValueError, "Incompatible"):
            render(self.ws, "lossless")
        report = render(self.ws)
        self.assertEqual(report["mode"], "normalized")
        self.assertIn("-/filter_complex", report["command"])
        self.assertTrue(report["mask_sha256"])
        frames = run("ffmpeg", "-v", "error", "-i", report["output"], "-pix_fmt", "gray",
                     "-f", "rawvideo", "-").stdout

        def contrast(n, x):
            return pstdev(frames[(112*n+y)*192+x+dx] for y in range(40, 72) for dx in range(24))

        self.assertGreater(contrast(1, 30), 80)
        self.assertLess(contrast(9, 30), 20)
        self.assertGreater(contrast(9, 140), 80)
        self.assertLess(contrast(24, 84), 20)
        self.assertLess(contrast(39, 140), 20)
        self.assertGreater(contrast(39, 30), 80)
        self.assertGreater(contrast(45, 140), 80)
        pcm = array("h", run("ffmpeg", "-v", "error", "-i", report["output"],
                             "-ac", "1", "-f", "s16le", "-").stdout)
        self.assertGreater(pstdev(pcm[5000:19000]), 1000)
        self.assertLess(pstdev(pcm[30500:50000]), 5)
        self.assertGreater(pstdev(pcm[64000:74000]), 1000)
        item["mute_ranges"] = [[.1, 9]]
        save_json(self.edl, {"clips": [item]})
        with self.assertRaisesRegex(ValueError, "mute_ranges"):
            render(self.ws)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_mask_planes_use_full_integer_range(self):
        item = {"blur_regions": [{"keyframes": [[0, 0, 0, .5, 1], [1, 0, 0, .5, 1]]}]}
        for pix, peak in (("yuv420p", 255), ("yuv422p10le", 1023), ("yuv420p10le", 1023)):
            with self.subTest(pix=pix):
                graph = blur_graph(0, item, 0, 1, 1, Fraction(1), 16, 16, pix, self.ws.root)
                mask = next(s for s in graph if s.startswith("[mask0]"))
                mask = mask.removeprefix("[mask0]").removesuffix("[matte0]")
                raw = run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=16x16:r=1:d=1",
                          "-vf", f"format={pix},{mask}", "-pix_fmt", pix, "-f", "rawvideo", "-",
                          cwd=self.ws.root).stdout
                values = array("B" if peak == 255 else "H", raw)
                self.assertEqual(set(values), {0, peak})
                self.assertEqual(values.count(peak), len(values) // 2)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_overlapping_tracks_across_fractional_joins(self):
        item = self.make_clip()
        item.update(keep_ranges=[[0, 1], [1, 2], [2, 3]], mute_ranges=[[.7, 1.3]],
                    blur_regions=[{"keyframes": [[0, 0, .1, .45, .9], [3, 0, .1, .45, .9]]},
                                  {"keyframes": [[.5, .55, .1, 1, .9], [2.5, .55, .1, 1, .9]]}])
        save_json(self.edl, {"clips": [item], "transitions": [{"type": "fade", "duration": .2}] * 2,
                             "target": {"fps": "30000/1001", "codec": "prores",
                                        "width": 194, "height": 114}})
        report = render(self.ws)
        self.assertEqual(int(report["stream_timing"]["audio"]["nb_frames"]), report["audio_samples"])
        self.assertEqual(report["video_frames"], 78)
        frames = run("ffmpeg", "-v", "error", "-i", report["output"], "-pix_fmt", "gray",
                     "-f", "rawvideo", "-").stdout
        for n in (0, 21, 25, 49, 56, 77):
            left, right = [pstdev(frames[(n*114+y)*194+x+k] for y in range(40, 72) for k in range(16))
                           for x in (25, 144)]
            self.assertLess(left, 5)
            if n in (0, 77):
                self.assertGreater(right, 80)
            else:
                self.assertLess(right, 5)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_real_per_join_and_edges(self):
        item = self.make_clip()
        item.update(keep_ranges=[[0, .95], [1, 1.8], [1.8, 2.5], [2.5, 3]])
        edit = {"clips": [item], "target": {"fps": "30000/1001", "width": 162, "height": 98},
                "transitions": [{"type": "cut"}, {"type": "fade", "duration": .2}, {"type": "cut"}],
                "edges": {"intro": .15, "outro": .25}}
        save_json(self.edl, edit)
        report = render(self.ws)
        self.assertEqual(report["video_frames"], 28 + 24 + 21 + 15 - 6)
        self.assertEqual(report["filter_graph"].count("xfade="), 1)
        self.assertEqual(report["filter_graph"].count("acrossfade="), 1)
        frames = run("ffmpeg", "-v", "error", "-i", report["output"], "-pix_fmt", "gray",
                     "-f", "rawvideo", "-").stdout
        pixels = 162 * 98
        self.assertEqual(len(frames), report["video_frames"] * pixels)
        self.assertLess(max(frames[:pixels]), 10)
        self.assertLess(max(frames[-pixels:]), 10)
        self.assertGreater(max(frames[pixels*12:pixels*13]), 150)
