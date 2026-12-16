import argparse
import configparser
import json
import sys
from zipfile import BadZipFile

from .config import Workspace, workspace_path
from .doctor import doctor
from .photo.index import index
from .photo.pages import crop_review, tune_review
from .photo.decisions import import_decisions
from .photo.pp3 import PARAMS
from .photo.render import crop_preview, export, finalize, tune
from .photo.review import review_page
from .video.analyze import analyze
from .video.ingest import ingest
from .video.render import render
from .video.review import review_page as video_review_page
from .workspace import clean, init


def parser():
    location = argparse.ArgumentParser(add_help=False)
    location.add_argument("--workspace", metavar="PATH", default=argparse.SUPPRESS,
                          help="workspace root (overrides MEDIA_STUDIO_WORKSPACE)")
    root = argparse.ArgumentParser(prog="media-studio", parents=[location])
    groups = root.add_subparsers(required=True)
    groups.add_parser("doctor", parents=[location]).set_defaults(action=doctor)

    def group(name):
        return groups.add_parser(name, parents=[location]).add_subparsers(required=True)

    def command(parent, name, action, help_text):
        sub = parent.add_parser(name, help=help_text, description=help_text, parents=[location])
        sub.set_defaults(action=action)
        return sub

    workspace = group("workspace")
    command(workspace, "init", init, "Create the three workspace directories")
    cleanup = command(workspace, "clean", clean, "Preview recursive cleanup. Outputs are always retained")
    cleanup.add_argument("--scope", choices=("work", "inbox", "all"), default="work")
    confirm = cleanup.add_mutually_exclusive_group()
    confirm.add_argument("--yes", action="store_true", help="delete listed trees")
    confirm.add_argument("--dry-run", action="store_false", dest="yes", help="list only (default)")
    cleanup.set_defaults(yes=False)

    video = group("video")
    intake = command(video, "ingest", ingest, "Copy new videos, deduplicated by SHA-256")
    intake.add_argument("--dry-run", action="store_true")
    intake.add_argument("--device", help="override device label for new clips")
    intake.add_argument("--source", metavar="DIR", help="read-only source directory (defaults to 01_inbox)")
    analysis = command(video, "analyze", analyze, "Create proxies, contact sheets and draft EDL")
    model = analysis.add_mutually_exclusive_group()
    model.add_argument("--model", default="base", help="locally cached Whisper model or local path")
    model.add_argument("--no-transcribe", dest="model", action="store_const", const=None)
    command(video, "review-page", video_review_page, "Build a local video review page").add_argument(
        "--selection", metavar="JSON", help="import full or partial confirmation from this review")
    command(video, "render", render, "Render the reviewed edl.json").add_argument(
        "--mode", choices=("auto", "normalized", "lossless"))

    photo = group("photo")
    command(photo, "index", index, "Pair RAW and JPEG files and build previews").add_argument(
        "--source", metavar="DIR", help="read-only source directory (defaults to 01_inbox)")
    command(photo, "review-page", review_page, "Build the portable HTML review page").add_argument(
        "--selection", metavar="JSON", help="import the page's selection without approving exports")
    decisions = command(photo, "import-decisions", import_decisions,
                        "Validate or apply selection, crop_review or tone_review JSON")
    decisions.add_argument("--input", dest="path", metavar="JSON", required=True)
    decisions.add_argument("--dry-run", action="store_true")
    for name, action in (("crop-review", crop_review), ("tune-review", tune_review)):
        page = command(photo, name, action, "Build a combined offline decision page")
        page.add_argument("--id", nargs="+", dest="ids", help="subset of prepared selected IDs")
        page.add_argument("--groups", metavar="JSON", help="map IDs to scene names")
    preview = command(photo, "crop-preview", crop_preview, "Compare a crop with the review image")
    preview.add_argument("--id", required=True, dest="ident")
    tuning = command(photo, "tune", tune, "Develop RAW previews with RawTherapee")
    approve = command(photo, "finalize", finalize, "Approve the reviewed drafts for export")
    for sub in (preview, tuning):
        sub.add_argument("--crop", nargs=4, type=float, metavar=("X", "Y", "W", "H"),
                         required=sub is preview)
        sub.add_argument("--ratio", help="fit this ratio inside the crop, e.g. 3:2")
    angle_help = "degrees counterclockwise (negative for clockwise), -45 to 45"
    preview.add_argument("--angle", type=float, default=0, help=angle_help)
    for sub in (tuning, approve):
        sub.add_argument("--id", required=True, nargs="+", dest="ids")
    sizing = tuning.add_mutually_exclusive_group()
    sizing.add_argument("--size", nargs=2, type=int, metavar=("WIDTH", "HEIGHT"),
                        help="override verified oriented RAW dimensions")
    sizing.add_argument("--infer-size", action="store_true",
                        help="allow same-camera, same-mode measured dimensions for new crops")
    tuning.add_argument("--original", action="store_true", help="clear crop and rotation")
    tuning.add_argument("--preset", metavar="FILE.pp3", help="import tone settings only")
    tuning.add_argument("--reset-style", action="store_true",
                        help="discard previous tone settings, including a modified draft, keep approved framing")
    tuning.add_argument("--overrides", metavar="JSON", help="per-ID style overrides on top of group options")
    tuning.add_argument("--hl-recovery", nargs="?", const="on",
                        help="off, on (Coloropp), Blend, Luminance, CIELab, Color or Coloropp")
    tuning.add_argument("--no-hl-recovery", dest="hl_recovery", action="store_const", const="off")
    tuning.add_argument("--sharpening", action=argparse.BooleanOptionalAction, default=None)
    tuning.add_argument("--lens", action=argparse.BooleanOptionalAction, default=None)
    for name, (_, _, low, high) in PARAMS.items():
        number = float if name in ("angle", "tint", "exposure") else int
        tuning.add_argument("--" + name.replace("_", "-"), type=number,
                            help=angle_help if name == "angle" else f"{low} to {high}")
    batch = command(photo, "export", export, "Export approved RAW files and archive the recipes")
    batch.add_argument("--format", dest="kind", choices=("jpg", "tiff"), default="jpg")
    batch.add_argument("--name", choices=("source", "source-id", "id"), default="id",
                       help="id keeps existing output paths; use source for camera filenames")
    batch.add_argument("--csv", action="store_true", help="write a delivery manifest")
    batch.add_argument("--zip", action="store_true", help="publish a verified image and PP3 archive")
    batch.add_argument("--gallery", action="store_true", help="write an offline gallery")
    batch.add_argument("--dry-run", action="store_true")
    return root


def main(argv=None):
    args = vars(parser().parse_args(argv))
    action = args.pop("action")
    try:
        location = args.pop("workspace", None)
        if action == doctor:
            result = doctor()
        else:
            result = action(Workspace(workspace_path(location)), **args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, RuntimeError, LookupError, TypeError, ArithmeticError,
            configparser.Error, BadZipFile) as exc:
        print(f"media-studio: {exc}", file=sys.stderr)
        return 1
    return 0
