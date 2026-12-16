# AGENTS.md — Developer & AI Agent Guide for `media-studio`

This repository provides a local, deterministic CLI (`media-studio`) and two portable Agent Skills (`skills/video-ingest-edit` and `skills/raw-photo-curator`) for source-preserving video editing and RAW photo curation/developing.

## Non-Negotiable Invariants

1. **Source Fidelity (No Generative Edits)**:
   - Video: never apply AI frame interpolation, upscaling, beautification, or generative inpainting/outpainting. Use FFmpeg lossless stream copy or explicit normalized transcoding (`crf`, rational CFR, 48 kHz audio).
   - Photo: never use AI image generation/re-painting or simple Pillow/OpenCV color filters for final output. All preview/final RAW developing goes exclusively through `rawtherapee-cli` + INI `.pp3` profiles.
2. **Read-Only Source Protection**:
   - Never modify, rename, move, or delete files inside `01_inbox/` or external `--source` directories, and never write sidecar files into an external `--source` folder.
   - Workspace layout: `01_inbox/` (input) → `02_work/` (copies, proxies, manifests, HTML review pages, PP3 drafts, verification JSON) → `03_output/` (final deliverables).
   - `workspace clean` defaults to `--dry-run` and requires explicit `--yes`.
3. **Human-in-the-Loop & Fail-Closed Publishing**:
   - Video edits (`edl.json`) and photo approvals (`session.json` / `decisions.py`) require explicit user confirmation via local HTML review pages or CLI flags.
   - Exports verify dimensions, EXIF, recipe hashes, and output hashes before publishing (`verification.py` / `video/render.py`).

## Repository Map

- `src/media_studio/cli.py`: Argparse CLI entrypoint (`doctor`, `workspace`, `video`, `photo`).
- `src/media_studio/config.py`, `common.py`, `doctor.py`, `workspace.py`: Workspace resolution (`--workspace`, `MEDIA_STUDIO_WORKSPACE`, `config.toml`), path-traversal/symlink/hardlink guards (`child()`), external binary discovery, and batch ExifTool helpers.
- `src/media_studio/video/`:
  - `ingest.py`: SHA-256 deduplicated import / `--source`, multi-source clock normalization, device tagging.
  - `analyze.py`: Proxies, 5×4 PTS contact sheets (`sheets.json`), `silencedetect`, local `faster-whisper` SRT hooks, `edl.json`.
  - `timing.py`, `privacy.py`, `render.py`: Per-join transitions, rational frame timing, dynamic `sendcmd` + `maskedmerge` blur masks, `aeval` mutes, normalized vs lossless FFmpeg rendering.
  - `review.py`, `review.html`: Interactive video segment & privacy timeline review page.
- `src/media_studio/photo/`:
  - `index.py`: RAW+JPG pairing, batch EXIF, 1280px previews, Laplacian/histogram heuristics, burst grouping.
  - `review.py`: Initial selection HTML page (inline base64 up to 80 photos; relative `previews/` with filters/lazy loading above 80).
  - `crop-preview`, `render.py`, `pp3.py`: CCW-positive rotation convention (`angle`), RawTherapee actual dimension probing & caching (`measured`/`inferred`/`override`), deterministic PP3 composition (`neutral → preset → group CLI → overrides → geometry → resize`).
  - `pages.py`: Merged multi-photo `crop-review` and `tune-review` pages.
  - `decisions.py`: Semantic-digest version binding and staged decision imports.
  - `verification.py`, `delivery.py`, `stats.py`: Incremental verified export, Windows-safe naming (`id`, `source`, `source-id`), CSV manifest, SHA-256 verified ZIP, optional lazy gallery, stage stats.
- `skills/`:
  - `video-ingest-edit/`: `SKILL.md` + `references/` (`edl.schema.json`, `normalization.md`, `review-privacy.md`).
  - `raw-photo-curator/`: `SKILL.md` + `assets/` (`neutral.pp3`, `review.html`, `decision_review.html`, `__init__.py`).

## Shared Package Data Coupling

- In `pyproject.toml`, `media_studio.assets` is mapped directly to `skills/raw-photo-curator/assets`.
- `media_studio/video/review.html` lives inside `src/media_studio/video/`.
- Whenever editing `skills/` or HTML/PP3 assets, keep packaged files and any installed agent skill directories synchronized.

## Verification

Run the test suite from the repository root:

```sh
python -m pytest -v
```

Unit tests cover mocked/synthetic assets without requiring real private photos; real-engine video/photo tests run when `ffmpeg`, `ffprobe`, `exiftool`, `rawtherapee-cli`, and `node` are available. Never commit real user media, personal file paths, or exported outputs.
