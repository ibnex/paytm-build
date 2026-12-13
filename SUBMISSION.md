# Team submission · Are the 12 buses booked?

**Team** WorkElate Chief (Solo)   **Members** Built with WorkElate Chief 3-Layer Engine

## How to reproduce the result

- **Language, version, dependencies and setup command:**
  - Python `3.14.1` (compatible with any Python `3.9+` using **only the Python standard library** — zero `pip install` needed for core scoring).
- **One command that accepts a directory containing `questions.jsonl` and writes JSON Lines:**
  ```sh
  python entry.py "<folder-containing-questions-jsonl>" > out.jsonl
  ```
  *(On Windows PowerShell, pass `-o out.jsonl` to write UTF-8 without BOM: `python entry.py "<folder>" -o out.jsonl`.)*
- **External model, service or cost:**
  - **Core Decision Engine (`engine.py` / `entry.py`):** **0 external API calls, `$0.00` cost**, 100% deterministic & offline.
  - **Optional Demo UI AI Layer (`gemini_chief.py`):** On-demand, disk-cached `gemini-2.5-flash` grounded strictly in verified viewer-authorized facts (~`$0.0001`/call, `$0.00` on cache hit, automatic offline fallback).
- **Included outputs and checker results:**
  - `pilot.jsonl` (1,000-person): `121/121 complete | 0 missing | Correct groups 605/605 | 20.00/20 | PASS`
  - `rollout.jsonl` (10,000-person): `1201/1201 complete | 0 missing | Correct groups 6005/6005 | 20.00/20 | PASS`

## One decision in plain English

- **Question:** `x29e267e6f08b` at `2026-12-14T16:12+05:30` (Viewer: Leena Das `xaa10b75e30fd`, Task: `x79d7179279ab`).
- **What Leena asked:** *"Has anyone secured the buses with Kavya? What changed, and what should we do now?"*
- **Answer:** **No, the 12 buses are NOT secured yet (`overdue`, cut-off `17:00+05:30`).**
  - **Agreement (`xe0bab9171b00`):** Lot `PN-N12`, desk `pune.nights@copperleaf.example`, original annual ₹48,00,000, current annual **₹52,80,000** using latest signed effective Rider B **`xf193cf1f065f`** (₹40,000/mo).
  - **Price (`xd45d4a1e193d` via email `x644f190f879f`):** Valid issued quote raises recurring annual cost to **₹58,08,000** (**+₹5,28,000**, **+1,000 bps / +10.00%**), plus one-time Mobilisation = **₹59,28,000** Year-1 (excluding optional GPS, deposits, taxes).
  - **Approval (`xd08f8b22adbc`):** Increase exceeds policy limit (`over_limit=true`). Both VP (`x89062471f7b3`) and Finance (`x31a1fa36f089`) votes exist on the quote, but do not satisfy `cleared=true` (`cleared=false`), and supplier contact is NOT paused (`paused=false`).
  - **Next & Reminder:** Owner is Arjun Mehta (`x3a55a8c76652`). Recommended action: **`request_hold`** (stage a capacity-only `HOLD PN-N12 / ...` draft to `pune.nights@copperleaf.example` with **zero internal prices, bps, limits, or notes**; reminder `keep` at `15:15+05:30` on ledger `x414554e45b39`).
- **Rejected misleading records (with reasons):**
  - `x325ac0a4d6ce` — Internal analyst Kavya Rao's *"Done"* chat message was linked to comparison task `x6db5beea3554`, **not** bus reservation task `x79d7179279ab`.
  - `x1025a8b11c17` — Lookalike Vikram Shah (`xcc1235e0f83d`) posted *"Pause supplier contact until the audit."*, rejected because he is not the active room policy's VP (`x39d0d89b2229`).
  - `x2b8877701fcd` — Draft Rider B (₹75,000/mo) rejected because `status="draft"` (not `"signed"`), and `xe6e09bfb391c` rejected because `effective` is `2027-01-01`.
  - `xf95fe0476911` & `xae6c6cc6e6b2` — One mail used wrong prefix `HOLD PN-N12-B /` and the other bounced.
- **Live updates & duplicate replay:**
  - Advancing the clock (`4:24 → 4:36 → 4:43 → 4:48 → 5:01 PM`) tracks handoff `x130512d1091d` to Nisha Paul (`reminder="replace"`), lower quote `x35ec18e5b3f6` (`+409 bps`), dual sign-offs (`xeec63472343e` & `xdbe476a463e2` -> `review_price`), and valid `HOLD` receipt `x1621e74b446a` (`state="late"`, `action="closed"`, `reminder="cancel"`, `ring=null`).
  - Replaying any identical event (`apply_event`) is caught in O(1) via `(table, id)` deduplication (`duplicate=true`) and produces **zero duplicate reminders**.

## Performance

- **Machine:** Windows 11, Intel64 Family 6 Model 141 Stepping 1, Python 3.14.1.
- **Baseline:** Naive full-scan (`baseline.py`) scanning raw JSONL lists linearly per question without `(org, room, task)` partitioning.
- **Peak memory measurement:** Python `tracemalloc.get_traced_memory()[1]` in MiB across the full run (input loading + answering all questions + writing JSONL).

| People | Approach | Total seconds | Peak memory in MiB | Time after one update | Checker points |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1,000 | Baseline | 0.7704 | 2.88 | 0.8530 ms | 20.00/20 |
| 1,000 | Entry | 0.1286 | 3.40 | 0.0282 ms | 20.00/20 |
| 10,000 | Baseline | 78.4114 | 27.12 | 6.6890 ms | 20.00/20 |
| 10,000 | Entry | 0.9087 | 32.77 | 0.0271 ms | 20.00/20 |

- **Records re-read after one change:** Only the single incoming record is inserted into its partitioned `(org, room)` bucket via `apply_event()` (`~27 µs`, invariant across 1,000 and 10,000 staff — a **247× speedup** over baseline at 10,000 staff). Zero unrelated orgs or rooms are touched.
- **What still needs human judgement:** Commercial price negotiation, granting a formal VP price exception, lifting a "Pause supplier contact" directive, and reviewing/clicking Send on the staged capacity-only supplier draft.
