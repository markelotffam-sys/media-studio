"""Strict ordered decision imports. Only an explicit, versioned tone approval can finalize."""
import hashlib
import json
from pathlib import Path
import re

from .index import catalog, source_dir
from .pp3 import validate_geometry
from ..common import read_json, save_json, write_bytes
from ..config import child


def semantic_digest(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def unique_ids(ids):
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError("Expected a list of photo IDs")
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate photo IDs")
    return ids


def _snapshot(base, path, value):
    # Keep earlier drafts available when a partial re-tune changes the batch digest.
    previous = child(base, "snapshots", path.stem, semantic_digest(value) + ".json")
    if not previous.exists():
        write_bytes(previous, path.read_bytes())


def remember(base, path, value):
    if path.is_file():
        prior = read_json(path, strict=True)
        if prior == value:
            return
        _snapshot(base, path, prior)
    save_json(path, value)


def _matches(path, data, expected):
    # Older review pages signed the exact bytes (with or without a final newline).
    payload = path.read_bytes()
    return expected in {semantic_digest(data), hashlib.sha256(payload).hexdigest(),
                        hashlib.sha256(payload.rstrip(b"\r\n")).hexdigest()}


def _bound(base, filename, expected, *, history=False):
    if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError(f"Missing or invalid digest for {filename}")
    path = child(base, filename)
    data = read_json(path, strict=True)
    if _matches(path, data, expected):
        return data
    # A receipt can be a differently formatted copy of the current document.
    receipt = child(base, "decisions", expected + ".json")
    if receipt.is_file() and hashlib.sha256(receipt.read_bytes()).hexdigest() == expected:
        if semantic_digest(read_json(receipt, strict=True)) == semantic_digest(data):
            return data
    if history:
        folder = child(base, "snapshots", path.stem)
        for entry in folder.glob("*.json"):
            old = child(folder, entry.name)
            previous = read_json(old, strict=True)
            if _matches(old, previous, expected):
                return previous
    raise ValueError(f"Stale or unknown digest for {filename}")


def _entries(items):
    if not isinstance(items, list) or not all(isinstance(p, dict) for p in items):
        raise ValueError("Expected photo entries")
    unique_ids([p["id"] for p in items])
    return {p["id"]: p for p in items}


def _geometry(proposal, choice):
    if choice == "original":
        return {"original": True}
    if proposal.get("angle") and proposal.get("angle_convention") not in (None, "ccw-positive"):
        raise ValueError("Unknown angle convention")
    if not -45 <= proposal.get("angle", 0) <= 45:
        raise ValueError("Angle out of range")
    # Only validate normalized geometry here. Pixel rounding uses the decoder later.
    validate_geometry(proposal["crop"], proposal.get("ratio"))
    return {"crop": proposal["crop"], "angle": proposal.get("angle", 0),
            "ratio": proposal.get("ratio")}


def crop_choices(session):
    """Recover framing confirmed before per-photo ballot persistence was added."""
    choices = session.setdefault("crop_choices", {})
    for ident, framing in session.get("framing", {}).items():
        if framing and ident not in choices:
            choice = "original" if framing.get("original") else "suggested"
            choices[ident] = {"id": ident, "choice": choice}
    return choices


def import_decisions(ws, path, dry_run=False, selection_only=False):
    from .render import verify

    base = ws.work("photo")
    target = child(base, "session.json")
    session = read_json(target, strict=True)
    rows = catalog(ws)
    source = Path(path)
    raw = source.read_bytes()
    data = read_json(source, strict=True)
    if raw != source.read_bytes():
        raise ValueError("Decisions changed during import")
    if not isinstance(data, dict):
        raise ValueError("Expected a decision object")
    stage = data.get("stage", "selection")
    approved, stale, revoked = [], [], []
    if stage == "selection":
        ids = unique_ids(data["selected"])
        if any(i not in rows for i in ids):
            raise ValueError("Unknown selection IDs")
        filename = "selection.json"
        revoked = [k for k in session["final"] if k not in ids]
        session["selected"] = ids
        for field in ("final", "framing", "crop_choices", "tone_choices"):
            if field in session:
                session[field] = {k: v for k, v in session[field].items() if k in ids}
        data = {"selected": ids}
    elif stage in ("crop_review", "tone_review") and not selection_only:
        selection = _bound(base, "selection.json", data.get("selection_sha256"))
        if selection["selected"] != session["selected"]:
            raise ValueError("Selection changed")
        items = _entries(data["photos"])
        if not set(items) <= set(session["selected"]) or not set(items) <= rows.keys():
            raise ValueError("Decisions include unknown or unselected IDs")
        crop_stage = stage == "crop_review"
        if crop_stage:
            filename = "crop_decisions.json"
            previous_choices = crop_choices(session)
            refs = _entries(_bound(base, "crop_proposals.json", data.get("proposals_sha256")))
            choices = {"suggested", "original", "pending", "defer"}
        else:
            filename = "tone_decisions.json"
            crop_doc = _bound(base, "crop_decisions.json", data.get("crop_decisions_sha256"), history=True)
            if crop_doc.get("stage") != "crop_review":
                raise ValueError("Missing crop confirmation")
            crop_items = _entries(crop_doc["photos"])
            refs = _entries(_bound(base, "draft_check.json", data.get("drafts_sha256"), history=True))
            choices = {"approve", "adjust", "pending", "defer"}
            root = source_dir(ws)
        for ident, item in items.items():
            choice = item["choice"]
            if choice not in choices or not isinstance(item.get("memo", ""), str):
                raise ValueError(f"Bad decision for {ident}")
            ref = refs[ident]
            if any(k in ref and k in item and ref[k] != item[k] for k in ("group", "number")):
                raise ValueError(f"Identifier mismatch for {ident}")
            row = rows[ident]
            if crop_stage:
                if ref.get("raw_sha256", row["raw_sha256"]) != row["raw_sha256"]:
                    raise ValueError(f"Stale crop for {ident}")
                framing = session.setdefault("framing", {})
                geometry = _geometry(ref, choice) if choice in ("original", "suggested") else None
                previous_choices[ident] = item
                if ident not in framing or framing[ident] != geometry:
                    framing[ident] = geometry
                    session.get("tone_choices", {}).pop(ident, None)
                    session.get("drafts", {}).pop(ident, None)
                    session.get("dimensions", {}).pop(ident, None)
                    if session["final"].pop(ident, None):
                        revoked.append(ident)
                continue
            stamp = session.get("drafts", {}).get(ident)
            # A stale ballot must not revoke a newer, independently approved draft.
            if (not stamp or crop_items.get(ident, {}).get("choice") not in ("original", "suggested")
                    or ref.get("recipe_sha256") != stamp["recipe"]
                    or item.get("recipe_sha256") != stamp["recipe"]
                    or ref.get("raw_sha256") != stamp["raw"]
                    or ref.get("engine") != stamp.get("engine")
                    or (stamp.get("preview") and ref.get("preview_sha256") != stamp["preview"])):
                stale.append(ident)
                continue
            try:
                verify(ws, row, stamp, root)
            except (ValueError, OSError):
                stale.append(ident)
                if session["final"].pop(ident, None):
                    revoked.append(ident)
                continue
            session.setdefault("tone_choices", {})[ident] = item
            if choice == "approve":
                session["final"][ident] = stamp
                approved.append(ident)
            elif session["final"].pop(ident, None):
                revoked.append(ident)
    else:
        raise ValueError("Unexpected decision stage")
    # A partial ballot must not orphan a previously reviewed group. Keep the
    # original submission bytes below, and sign the effective set separately.
    if stage == "crop_review" and len(session.get("crop_choices", {})) > len(items):
        choices = session["crop_choices"]
        data = {**data, "photos": [choices[i] for i in session["selected"] if i in choices]}
    fingerprint = semantic_digest(data)
    if not dry_run:
        # Keep the submitted bytes for provenance and a sanitized working document.
        receipt = child(base, "decisions", hashlib.sha256(raw).hexdigest() + ".json")
        if not receipt.exists():
            write_bytes(receipt, raw)
        dest = child(base, filename)
        remember(base, dest, data)
        session.setdefault("decision_hashes", {})[stage] = fingerprint
        save_json(target, session)
    return {"stage": stage, "dry_run": dry_run, "sha256": fingerprint,
            "approved": approved, "revoked": revoked, "stale": stale}
