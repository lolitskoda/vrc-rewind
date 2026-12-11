"""Run with python -m tests.benchmark to measure a synthetic large history."""

import argparse
import importlib
import tempfile
import time
import tracemalloc
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median


def run(collector):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        logs = root / "logs"
        logs.mkdir()
        for index in range(400):
            (logs / f"output_log_{index:04}.txt").write_text(
                "2026.01.01 00:00:00 Log - [Behaviour] Joining wrld_fixture\n", encoding="ascii"
            )
        with closing(collector.open_store(root / "activity.sqlite3")) as db:
            scan = collector.LogCollector().collect if hasattr(collector, "LogCollector") else collector.collect
            scan(db, logs)
            timings = []
            for _ in range(8):
                start = time.perf_counter()
                scan(db, logs)
                timings.append(time.perf_counter() - start)
            now = datetime(2025, 1, 1)
            with db:
                for index in range(100_000):
                    stamp = (now + timedelta(minutes=index * 8)).isoformat()
                    kind = "visit" if index % 13 == 0 else "joined"
                    key = f"{kind}_{index % 800}"
                    collector.merge_event(db, (f"{index // 1000:064x}", index, stamp, kind, key, key))
            start = time.perf_counter()
            summary, _ = collector.live_data(db, True)
            elapsed = time.perf_counter() - start
            tracemalloc.start()
            collector.live_data(db, True)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            print(f"Idle scan median: {median(timings) * 1000:.1f} ms")
            print(f"Aggregate time: {elapsed:.3f} seconds")
            print(f"Peak Python allocations during aggregation: {peak / 1024**2:.2f} MiB")
            print(f"Visits counted: {summary[0]:,}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collector", default="collector", help="Importable collector module for comparison")
    run(importlib.import_module(parser.parse_args().collector))
