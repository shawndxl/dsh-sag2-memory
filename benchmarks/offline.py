"""Run with python benchmarks/offline.py after installing the project."""

import json
import math
import tempfile
from collections import Counter
from pathlib import Path
from time import perf_counter

from dsh_sag2_memory import MemoryItem, MemoryStore, Sag2Engine


# Each query has one relevant ID. The overlapping owner/Agent terms probe both scopes.
QUERIES = {
    "project:example": [
        ("scope 过滤 排序", "bench-005"),
        ("来源 traceId 有效期", "bench-007"),
        ("SQLite 墓碑 审计", "bench-003"),
        ("owner Agent 私有记忆", "bench-004"),
        ("JEV degraded", "bench-014"),
        ("Git branch 过滤", "bench-013"),
        ("记忆写入先进入候选状态", "bench-002"),
    ],
    "owner": [("owner Agent 私有偏好", "bench-owner-001")],
}
ROUNDS = 5


def evaluate(store: MemoryStore, snapshot_dir: Path | None = None) -> dict:
    times_ms = []
    statuses = Counter()
    found = leaks = 0
    reciprocal_ranks = 0.0
    for index, (scope, cases) in enumerate(QUERIES.items()):
        options = {"allowed_scopes": [scope], "top_k": 5}
        if snapshot_dir is not None:
            engine = Sag2Engine(snapshot_dir / f"scope-{index}.sqlite")
            store.rebuild_sag2(engine, allowed_scopes=[scope])
            options["sag2"] = engine

        for query, _ in cases:
            store.search(query, **options)
        for query, expected in cases * ROUNDS:
            start = perf_counter()
            result = store.search(query, **options)
            times_ms.append((perf_counter() - start) * 1000)
            statuses[result.retrieval_status] += 1
            ids = [hit.memory.id for hit in result.hits]
            leaks += sum(hit.memory.namespace != scope for hit in result.hits)
            if expected in ids:
                found += 1
                reciprocal_ranks += 1 / (ids.index(expected) + 1)

    samples = len(times_ms)
    return {
        "samples": samples,
        "Recall@5": found / samples,
        "MRR@5": round(reciprocal_ranks / samples, 4),
        "scopeLeaks": leaks,
        "p95Ms": round(sorted(times_ms)[math.ceil(0.95 * samples) - 1], 3),
        "retrievalStatuses": statuses,
    }


def main() -> None:
    fixture = Path(__file__).with_name("memory-fixture.jsonl")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with MemoryStore(root / "memory.sqlite") as store:
            for line in fixture.read_text(encoding="utf-8").splitlines():
                item = MemoryItem.from_dict(json.loads(line))
                store.propose(item, allowed_scopes=item.scope)
                store.commit(item.id, allowed_scopes=item.scope)
            report = {"sqlite": evaluate(store)}
            if Sag2Engine.available():
                report["sag2"] = evaluate(store, root)
            else:
                report["sag2"] = {"skipped": "optional SAG2 unavailable"}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
