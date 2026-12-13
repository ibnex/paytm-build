# WorkElate Chief — The 5 PM Decision Engine (Renewal)

A **3-layer AI Agent Decision System** built for the **WorkElate × Paytm AI Build & Hired Sprint 2.0** (Problem 2: *Are the 12 buses booked?*):

1. **Core Indexed Temporal Engine (`engine.py`, `entry.py`)** — Pure Python 3.9+ standard-library deterministic engine with `(org, room, task)` partitioning, `bisect` temporal indexing, strict access/privacy isolation, O(1) duplicate deduplication, and sub-millisecond incremental single-record updates. Scores **20/20** on Pilot (1,000) and **20/20** on Rollout (10,000) at **$0.00 LLM cost**.
2. **Surgical Gemini AI Layer (`gemini_chief.py`)** — On-demand, disk-cached, privacy-sanitized `gemini-2.5-flash` layer (with automatic offline fallback) grounded strictly in verified, viewer-authorised facts for plain-English executive briefs and live Q&A.
3. **WorkElate-Native Live Workspace (`demo_server.py`, `ui/index.html`)** — Interactive 3-pane workspace UI matching WorkElate's design language with live clock scrubbing (`4:12 → 5:01 PM`), rejected-trap proof cards, duplicate-event replay, unauthorized-viewer lockout test, benchmark comparison, and Chief AI drawer.

## Quick Start

```bash
# Run CLI on any fresh folder containing questions.jsonl
python entry.py "<path-to-renewal-folder>" > out.jsonl

# Run benchmarks (Baseline vs Indexed Entry)
python benchmark.py

# Launch WorkElate Chief Live Demo UI
python demo_server.py
```
