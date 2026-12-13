"""Benchmark Baseline (full-scan) vs Indexed Entry (incremental) at 1,000 and 10,000.

Measures total run time (input loading -> output write), peak Python memory via
tracemalloc (MiB), single-record update latency, and verifies checker scores.
"""
from __future__ import annotations

import json
import platform
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

from baseline import answer_naive, load_raw
from engine import RenewalIndex

REPO = Path(__file__).resolve().parent
DATA_ROOT = REPO.parent / "WorkElate-Both-Participants" / "WorkElate-Both-Participants" / "Renewal" / "data"
CHECKER = REPO.parent / "WorkElate-Both-Participants" / "WorkElate-Both-Participants" / "Renewal" / "check.py"


def run_baseline_bench(folder: Path, out_file: Path) -> dict:
    tracemalloc.start()
    t0 = time.perf_counter()

    data = load_raw(folder)
    questions = [json.loads(l) for l in (folder / "questions.jsonl").open("r", encoding="utf-8") if l.strip()]
    with out_file.open("w", encoding="utf-8", newline="\n") as fh:
        for q in questions:
            res = answer_naive(q, data)
            res["q"] = q["id"]
            fh.write(json.dumps(res, allow_nan=False, separators=(",", ":")) + "\n")

    t1 = time.perf_counter()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    # Single-update time for naive baseline: must re-evaluate / re-scan from raw tables
    u0 = time.perf_counter()
    sample_q = dict(questions[0], at="2026-12-14T16:45+05:30")
    new_mail = {
        "id": "bench_evt_001",
        "org": sample_q["org"],
        "room": data["tasks"][0]["room"],
        "at": "2026-12-14T16:44+05:30",
        "thread": "bench_thread",
        "sender": "arjun.mehta@tamarind.example",
        "to": "desk@sample.example",
        "subject": "Bench",
        "body": "Bench",
        "files": [],
        "delivery": "draft",
    }
    data["mail"].append(new_mail)
    _ = answer_naive(sample_q, data)
    u1 = time.perf_counter()

    return {
        "total_sec": round(t1 - t0, 4),
        "peak_mib": round(peak / (1024 * 1024), 2),
        "single_update_ms": round((u1 - u0) * 1000, 3),
    }


def run_entry_bench(folder: Path, out_file: Path) -> dict:
    tracemalloc.start()
    t0 = time.perf_counter()

    idx = RenewalIndex.from_folder(folder, track_rooms=False)
    questions = [json.loads(l) for l in (folder / "questions.jsonl").open("r", encoding="utf-8") if l.strip()]
    with out_file.open("w", encoding="utf-8", newline="\n") as fh:
        for q in questions:
            res = idx.answer_question(q, include_trace=False)
            res["q"] = q["id"]
            fh.write(json.dumps(res, allow_nan=False, separators=(",", ":")) + "\n")

    t1 = time.perf_counter()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    # Incremental single-record update latency (averaged over 100 incremental updates for precision)
    sample_q = dict(questions[0], at="2026-12-14T16:45+05:30")
    task = idx.tasks_by_key[(sample_q["org"], sample_q["task"])]
    u0 = time.perf_counter()
    for i in range(100):
        idx.apply_event(
            "chat",
            {
                "id": f"bench_chat_{i}",
                "org": sample_q["org"],
                "room": task["room"],
                "at": "2026-12-14T16:44+05:30",
                "writer": "x_nobody",
                "text": "Ping",
                "link": task["id"],
            },
        )
        _ = idx.answer_question(sample_q, include_trace=False)
    u1 = time.perf_counter()

    return {
        "total_sec": round(t1 - t0, 4),
        "peak_mib": round(peak / (1024 * 1024), 2),
        "single_update_ms": round(((u1 - u0) / 100.0) * 1000, 4),
    }


def grade(size: str, out_file: Path) -> str:
    res = subprocess.run(
        [sys.executable, str(CHECKER), "renewal", size, str(out_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in res.stdout.splitlines():
        if "/20" in line:
            return line.split("|")[-1].strip()
    return "ERR"


def main() -> None:
    results = {
        "machine": {
            "python": platform.python_version(),
            "os": f"{platform.system()} {platform.release()}",
            "cpu": platform.processor(),
            "memory_metric": "Python tracemalloc peak MiB (full run: load + answer + write JSONL)",
        },
        "runs": [],
    }
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for size in ("1000", "10000"):
            folder = DATA_ROOT / size / "renewal"
            base_out = tmp_dir / f"base_{size}.jsonl"
            entry_out = tmp_dir / f"entry_{size}.jsonl"

            b = run_baseline_bench(folder, base_out)
            b["score"] = grade(size, base_out)
            b["size"] = size
            b["approach"] = "Baseline"

            e = run_entry_bench(folder, entry_out)
            e["score"] = grade(size, entry_out)
            e["size"] = size
            e["approach"] = "Entry"

            results["runs"].extend([b, e])

    out_path = REPO / "benchmark_results.json"
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
