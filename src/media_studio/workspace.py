import shutil

from .config import AREAS, child


def init(ws):
    for name in AREAS:
        child(ws.root, name).mkdir(parents=True, exist_ok=True)
    return {"workspace": str(ws.root), "folders": AREAS}


def clean(ws, scope="work", yes=False):
    folders = {"work": [ws.work()], "inbox": [ws.inbox], "all": [ws.work(), ws.inbox]}
    targets = []
    for folder in folders[scope]:
        if folder.is_dir():
            for entry in sorted(folder.iterdir()):
                targets.append(child(folder, entry.name))
    if yes:
        for path in targets:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
    return {"dry_run": not yes, "scope": scope, "recursive": True,
            "targets": [str(p) for p in targets]}
