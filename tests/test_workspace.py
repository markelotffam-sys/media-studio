from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from media_studio.cli import main
from media_studio.common import run, timestamp
from media_studio.config import Workspace, child, workspace_path
from media_studio.doctor import doctor
from media_studio.workspace import clean, init


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.ws = Workspace(self.root / "影像 workspace")
        init(self.ws)

    def cli(self, *argv):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(list(argv)), 0)
        return json.loads(output.getvalue())

    def test_default_config_environment_and_argument_precedence(self):
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.root)
        with patch.dict(os.environ, {"MEDIA_STUDIO_WORKSPACE": ""}):
            self.assertEqual(workspace_path(), Path("media-workspace").resolve())
            Path("config.toml").write_text('workspace = "from-file"', encoding="utf-8")
            self.assertEqual(workspace_path(), Path("from-file").resolve())
            os.environ["MEDIA_STUDIO_WORKSPACE"] = "from-env"
            self.assertEqual(workspace_path(), Path("from-env").resolve())
            self.assertEqual(workspace_path("arg"), Path("arg").resolve())

    def test_workspace_argument_any_level(self):
        for index in range(3):
            args = ["workspace", "init"]
            args[index:index] = ["--workspace", str(self.ws.root)]
            result = self.cli(*args)
            self.assertEqual(Path(result["workspace"]), self.ws.root.resolve())
            self.assertEqual(len(result["folders"]), 3)

    def test_clean_defaults_and_confirmed_work(self):
        original = self.ws.inbox / "keep.jpg"
        original.write_bytes(b"original")
        nested = self.ws.work("photo")
        nested.mkdir()
        (nested / "x").touch()
        output = self.ws.output("keep.jpg")
        output.touch()
        args = ("workspace", "clean", "--workspace", str(self.ws.root))
        for extra in ([], ["--dry-run"], ["--scope", "all"]):
            plan = self.cli(*args, *extra)
            self.assertTrue(plan["dry_run"])
            self.assertIn(str(nested), plan["targets"])
            self.assertNotIn(str(output), plan["targets"])
            self.assertTrue(nested.exists())
            self.assertTrue(original.exists())
        self.assertFalse(self.cli(*args, "--yes")["dry_run"])
        self.assertFalse(nested.exists())
        self.assertEqual(original.read_bytes(), b"original")
        self.assertTrue(output.exists())

    def test_clean_inbox_only_and_all_preserve_output_skeleton(self):
        for scope in ("inbox", "all"):
            (self.ws.inbox / "x").touch()
            self.ws.work("x").touch()
            self.ws.output("x").touch()
            clean(self.ws, scope, True)
            self.assertEqual(self.ws.work("x").exists(), scope == "inbox")
            self.assertEqual(list(self.ws.inbox.iterdir()), [])
            self.assertTrue(self.ws.work().is_dir())
            self.assertTrue(self.ws.output("x").is_file())

    def test_conflicting_confirmation_rejected(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(["workspace", "clean", "--yes", "--dry-run"])

    def test_workspace_and_child_escape_rejected(self):
        for path in ("../01_inbox/original", self.ws.inbox, "a/../b", "file:stream"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                child(self.ws.work(), path)
        for path in (self.ws.inbox / "nested", self.ws.output(), self.root.anchor):
            with self.assertRaises(ValueError):
                workspace_path(path)

    def test_hardlinks_cannot_write_through_to_inbox(self):
        original = self.ws.inbox / "original"
        original.write_bytes(b"safe")
        alias = self.ws.work("index.json")
        try:
            alias.hardlink_to(original)
        except OSError:
            alias.write_bytes(b"simulated")
            real_stat = Path.stat
            mode = alias.stat().st_mode
            fake_stat = lambda p, **kw: (
                SimpleNamespace(st_mode=mode, st_nlink=2, st_file_attributes=0)
                if p == alias else real_stat(p, **kw)
            )
            with patch.object(Path, "stat", fake_stat):
                with self.assertRaises(ValueError):
                    self.ws.work("index.json")
        else:
            with self.assertRaises(ValueError):
                self.ws.work("index.json")
        self.assertEqual(original.read_bytes(), b"safe")

    def test_reparse_directory_not_followed_by_clean(self):
        guarded = self.ws.work()
        with patch("media_studio.config.is_link", side_effect=lambda p: p == guarded):
            with self.assertRaisesRegex(ValueError, "Linked"):
                clean(self.ws, "all", True)

    def test_doctor_optional_and_missing_binary_hints(self):
        with patch("media_studio.doctor.find_tool", return_value=None), \
                patch("media_studio.doctor.find_spec", return_value=None):
            report = doctor()
        for name in ("ffmpeg", "ffprobe", "exiftool", "rawtherapee-cli"):
            hints = " ".join(report[name]["install"])
            for tool in ("winget", "brew", "apt"):
                self.assertIn(tool, hints)
        for name in ("Pillow", "opencv-python", "faster-whisper"):
            self.assertFalse(report[name]["available"])
            self.assertIn(name, report[name]["install"])

    def test_missing_binary_and_cli_error(self):
        with patch("media_studio.common.shutil.which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "doctor"):
                run("rawtherapee-cli")
        error = StringIO()
        with redirect_stderr(error):
            self.assertEqual(main(["video", "render", "--workspace", str(self.ws.root)]), 1)
        self.assertIn("edl.json", error.getvalue())

    def test_windows_photo_tools_respect_path_and_numeric_versions(self):
        from media_studio.common import find_tool
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for version in ("5.9", "5.13", "unrelated"):
                (root / "RawTherapee" / version).mkdir(parents=True)
            cli = root / "RawTherapee" / "5.13" / "rawtherapee-cli.exe"
            exif = root / "Programs" / "ExifTool" / "ExifTool.exe"
            found = {str(cli), str(exif), str(cli.parent.parent / "5.9" / cli.name)}
            with patch.dict("os.environ", {"ProgramFiles": folder, "LOCALAPPDATA": folder},
                            clear=True), patch("sys.platform", "win32"), \
                    patch("shutil.which", side_effect=lambda path: path if path in found else None):
                self.assertEqual(find_tool("rawtherapee-cli"), str(cli))
                self.assertEqual(doctor()["exiftool"]["path"], str(exif))
                found.add("rawtherapee-cli")
                self.assertEqual(find_tool("rawtherapee-cli"), "rawtherapee-cli")

    def test_camera_time_parsing(self):
        self.assertEqual(timestamp("invalid", "2024:02:03 11:22:33"), datetime(2024, 2, 3, 11, 22, 33))
        for value in ("2024-02-03T11:22:33Z", "2024-02-03T11:22:33+08:00"):
            expected = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
            self.assertEqual(timestamp("invalid", value), expected.replace(tzinfo=None))
        self.assertIsNone(timestamp(None, "n/a"))
