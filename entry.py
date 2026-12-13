"""Reproducible 1-command CLI for WorkElate Renewal (Problem 2).

Usage:
    python entry.py <folder_containing_questions_jsonl> > output.jsonl
"""
import argparse
import json
import sys
from pathlib import Path

from engine import RenewalIndex


def main() -> None:
    parser = argparse.ArgumentParser(description="WorkElate Chief — Renewal 5 PM Decision CLI")
    parser.add_argument("folder", type=Path, help="Directory containing questions.jsonl and table .jsonl files")
    parser.add_argument("-o", "--out", type=Path, default=None, help="Optional output file (UTF-8 without BOM)")
    args = parser.parse_args()

    idx = RenewalIndex.from_folder(args.folder, track_rooms=False)
    q_path = args.folder / "questions.jsonl"
    fh_out = args.out.open("w", encoding="utf-8", newline="\n") if args.out else sys.stdout
    try:
        out_write = fh_out.write
        with q_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                q = json.loads(line)
                res = idx.answer_question(q, include_trace=False)
                res["q"] = q["id"]
                out_write(json.dumps(res, allow_nan=False, separators=(",", ":")) + "\n")
    finally:
        if args.out is not None:
            fh_out.close()


if __name__ == "__main__":
    main()
