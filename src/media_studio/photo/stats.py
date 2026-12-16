"""Small stage counters, independent of approvals and recipe hashes."""
from time import perf_counter

from ..common import read_json, save_json
from ..config import child


class StageStats(dict):
    def __init__(self, stage):
        super().__init__(stage=stage, size_measurements=0, size_cache_hits=0,
                         size_inferred=0, size_overrides=0)
        self.started = perf_counter()

    def finish(self, base, *, persist=True, **counts):
        self.update(counts)
        self["elapsed_seconds"] = round(perf_counter() - self.started, 6)
        if persist:
            path = child(base, "photo_stats.json")
            stages = read_json(path, strict=True) if path.exists() else {}
            stages[self["stage"]] = dict(self)
            save_json(path, stages)
        return dict(self)
