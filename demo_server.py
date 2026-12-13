"""Local WorkElate Chief Demo Server (Python 3.9+ stdlib).

Serves the WorkElate-native 3-pane UI and exposes live endpoints backed directly
by RenewalIndex (engine.py) and GeminiChief (gemini_chief.py).
"""
from __future__ import annotations

import json
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlparse

from engine import RenewalIndex, parse_ts
from gemini_chief import GeminiChief, verify_supplier_draft_privacy

REPO = Path(__file__).resolve().parent
DATA_ROOT = REPO.parent / "WorkElate-Both-Participants" / "WorkElate-Both-Participants" / "Renewal" / "data"
UI_FILE = REPO / "ui" / "index.html"


class AppState:
    def __init__(self) -> None:
        self.indexes: Dict[str, RenewalIndex] = {}
        self.questions: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.cases: Dict[str, List[Dict[str, Any]]] = {}
        self.review_audit: List[Dict[str, Any]] = []
        self.chief = GeminiChief()
        self.load_size("1000")

    def load_size(self, size: str) -> RenewalIndex:
        if size not in ("1000", "10000"):
            raise ValueError("Invalid size")
        if size in self.indexes:
            return self.indexes[size]

        folder = DATA_ROOT / size / "renewal"
        idx = RenewalIndex.from_folder(folder, track_rooms=True)
        q_map: Dict[str, Dict[str, Any]] = {}
        by_task: Dict[str, List[Dict[str, Any]]] = {}
        with (folder / "questions.jsonl").open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                q = json.loads(line)
                q_map[q["id"]] = q
                by_task.setdefault(q["task"], []).append(q)

        cases: List[Dict[str, Any]] = []
        seen_labels: Dict[str, int] = {}
        for task_id, qlist in by_task.items():
            qlist_sorted = sorted(qlist, key=lambda x: (parse_ts(x["at"]) or 0, x["id"]))
            t = idx.tasks_by_key.get(("TW", task_id)) or {}
            room = t.get("room", "")
            src_doc = idx.docs_by_id.get(("TW", room, t.get("source", "")))
            raw_ctitle = (src_doc["raw"].get("title") or "") if src_doc else ""
            # Clean "Pune / Copperleaf Coaches / Night shift renewal SIGNED" -> "Pune · Copperleaf Coaches · Night shift"
            clean_label = raw_ctitle.replace(" renewal SIGNED", "").replace(" SIGNED", "").replace(" / ", " · ").strip()
            if not clean_label:
                clean_label = t.get("title", task_id)
            seen_labels[clean_label] = seen_labels.get(clean_label, 0) + 1
            if seen_labels[clean_label] > 1:
                clean_label = f"{clean_label} (#{seen_labels[clean_label]})"
            # Prefer Pune opening task first
            is_pune = task_id == "x79d7179279ab" or any(q["id"] in ("x29e267e6f08b", "x3f117b2f2c07") for q in qlist)
            # Find authorised lead viewer + unauthorised viewer if present
            auth_qs = []
            unauth_q = None
            for q in qlist_sorted:
                ans = idx.answer_question(q, include_trace=False)
                if ans["agreement"] is not None:
                    auth_qs.append(q)
                elif unauth_q is None:
                    unauth_q = q["id"]
            if not auth_qs:
                auth_qs = qlist_sorted
            cases.append({
                "task_id": task_id,
                "title": clean_label,
                "task_title": t.get("title", task_id),
                "summary": t.get("summary", ""),
                "room": room,
                "is_featured": is_pune,
                "unauth_question_id": unauth_q,
                "questions": [
                    {
                        "id": q["id"],
                        "at": q["at"],
                        "viewer": q["viewer"],
                        "viewer_name": (idx.staff_by_id.get((q["org"], q["viewer"])) or {}).get("name", q["viewer"]),
                        "text": q["text"],
                    }
                    for q in auth_qs
                ],
            })

        cases.sort(key=lambda c: (not c["is_featured"], c["title"], c["task_id"]))
        self.indexes[size] = idx
        self.questions[size] = q_map
        self.cases[size] = cases
        return idx


STATE = AppState()


class DemoHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return  # Keep terminal clean

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        if parsed.path in ("/", "/index.html"):
            if not UI_FILE.exists():
                self._send_json({"error": "UI file missing"}, 404)
                return
            html = UI_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if parsed.path == "/health":
            self._send_json({
                "status": "ok",
                "loaded_sizes": sorted(STATE.indexes.keys()),
                "telemetry": STATE.chief.telemetry(),
            })
            return

        if parsed.path == "/api/cases":
            size = (qs.get("size") or ["1000"])[0]
            try:
                STATE.load_size(size)
            except ValueError:
                self._send_json({"error": "Invalid size"}, 400)
                return
            self._send_json({"size": size, "cases": STATE.cases[size][:30]})
            return

        if parsed.path == "/api/decision":
            size = (qs.get("size") or ["1000"])[0]
            qid = (qs.get("q") or [""])[0]
            unauth = (qs.get("unauthorized") or ["0"])[0] == "1"
            try:
                idx = STATE.load_size(size)
            except ValueError:
                self._send_json({"error": "Invalid size"}, 400)
                return
            q = STATE.questions[size].get(qid)
            if not q:
                self._send_json({"error": f"Unknown question {qid}"}, 404)
                return
            if unauth:
                q = dict(q, viewer="x_unauthorized_viewer")
            t0 = time.perf_counter()
            res = idx.answer_question(q, include_trace=True)
            latency_us = round((time.perf_counter() - t0) * 1_000_000, 1)
            self._send_json({
                "q": q["id"],
                "question": q,
                "latency_us": latency_us,
                "result": res,
                "telemetry": STATE.chief.telemetry(),
            })
            return

        if parsed.path == "/api/benchmark":
            bp = REPO / "benchmark_results.json"
            if not bp.exists():
                self._send_json({"error": "benchmark_results.json not found yet"}, 404)
                return
            self._send_json(json.loads(bp.read_text(encoding="utf-8")))
            return

        if parsed.path == "/api/record":
            size = (qs.get("size") or ["1000"])[0]
            qid = (qs.get("q") or [""])[0]
            rec_id = (qs.get("id") or [""])[0]
            unauth = (qs.get("unauthorized") or ["0"])[0] == "1"
            try:
                idx = STATE.load_size(size)
            except ValueError:
                self._send_json({"error": "Invalid size"}, 400)
                return
            q = STATE.questions[size].get(qid)
            if not q:
                self._send_json({"error": f"Unknown question {qid}"}, 404)
                return
            if unauth:
                q = dict(q, viewer="x_unauthorized_viewer")
            ans = idx.answer_question(q, include_trace=False)
            if ans["agreement"] is None:
                self._send_json({"error": "Access denied: viewer has no active grant."}, 403)
                return

            org = q["org"]
            task = idx.tasks_by_key.get((org, q["task"]))
            if not task:
                self._send_json({"error": "Task not found"}, 404)
                return
            room = task["room"]
            q_at = parse_ts(q["at"]) or 0

            for tbl, rows in idx.room_records.get((org, room), {}).items():
                for rec in rows:
                    if rec.get("id") == rec_id:
                        if (parse_ts(rec.get("at")) or 0) <= q_at:
                            self._send_json({"table": tbl, "record": rec})
                            return
                        self._send_json({"error": "Record not yet visible at question timestamp."}, 404)
                        return

            staff_rec = idx.staff_by_id.get((org, rec_id))
            if staff_rec:
                self._send_json({"table": "staff", "record": staff_rec})
                return

            self._send_json({"error": f"Record {rec_id} not found in room at {q['at']}"}, 404)
            return

        self._send_json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json({"error": "Invalid JSON body"}, 400)
            return

        if parsed.path == "/api/replay":
            size = body.get("size", "1000")
            qid = body.get("q", "")
            unauth = bool(body.get("unauthorized", False))
            try:
                idx = STATE.load_size(size)
            except ValueError:
                self._send_json({"error": "Invalid size"}, 400)
                return
            q = STATE.questions[size].get(qid)
            if not q:
                self._send_json({"error": f"Unknown question {qid}"}, 404)
                return
            if unauth:
                q_chk = dict(q, viewer="x_unauthorized_viewer")
            else:
                q_chk = q
            chk = idx.answer_question(q_chk, include_trace=False)
            if chk["agreement"] is None:
                self._send_json({"error": "Blocked: unauthorized viewer cannot replay or inspect room events."}, 403)
                return

            task = idx.tasks_by_key.get((q["org"], q["task"]))
            if not task:
                self._send_json({"error": "Task not found"}, 404)
                return

            room_recs = idx.room_records.get((q["org"], task["room"]), {})
            sample_evt = None
            sample_tbl = "mail"
            for tbl in ("reminders", "mail", "chat"):
                if room_recs.get(tbl):
                    sample_tbl = tbl
                    sample_evt = room_recs[tbl][0]
                    break
            if not sample_evt:
                self._send_json({"error": "No event to replay"}, 404)
                return

            t0 = time.perf_counter()
            ev_res = idx.apply_event(sample_tbl, sample_evt)
            ans = idx.answer_question(q, include_trace=False)
            us = round((time.perf_counter() - t0) * 1_000_000, 1)
            self._send_json({
                "event_table": sample_tbl,
                "event_id": sample_evt["id"],
                "duplicate": ev_res["duplicate"],
                "update_latency_us": us,
                "next": ans["next"],
                "message": (
                    f"Idempotency verified: duplicate {sample_tbl} event ignored in {us} µs. "
                    f"Reminder state remains '{ans['next']['reminder']}' (max 1 active reminder per org & task)."
                ),
            })
            return

        if parsed.path == "/api/chief-ask":
            size = body.get("size", "1000")
            qid = body.get("q", "")
            prompt = body.get("prompt") or "Give Leena a crisp executive summary of the 5 decisions and what to do before 5 PM."
            unauth = bool(body.get("unauthorized", False))
            idx = STATE.load_size(size)
            q = STATE.questions[size].get(qid)
            if not q:
                self._send_json({"error": f"Unknown question {qid}"}, 404)
                return
            if unauth:
                q = dict(q, viewer="x_unauthorized_viewer")
            res = idx.answer_question(q, include_trace=True)
            reply = STATE.chief.ask(qid, q["at"], prompt, res)
            self._send_json(reply)
            return

        if parsed.path == "/api/review-action":
            size = body.get("size", "1000")
            qid = body.get("q", "")
            target = body.get("target", "supplier_draft")
            decision = body.get("decision", "approved_sim")
            text = body.get("text", "")
            try:
                idx = STATE.load_size(size)
            except ValueError:
                self._send_json({"error": "Invalid size"}, 400)
                return
            q = STATE.questions[size].get(qid)
            if not q:
                self._send_json({"error": f"Unknown question {qid}"}, 404)
                return
            res = idx.answer_question(q, include_trace=True)
            tr = res.get("_trace") or {}
            if not tr.get("authorized"):
                self._send_json({"error": "Access denied: viewer has no active grant."}, 403)
                return

            if target == "supplier_draft" and decision == "approved_sim":
                ok_priv = verify_supplier_draft_privacy(text, res)
                low = text.lower()
                for officer in (tr.get("vp_name"), tr.get("finance_name")):
                    if officer and officer.lower() in low:
                        ok_priv = False
                if not ok_priv:
                    self._send_json({
                        "ok": False,
                        "privacy_blocked": True,
                        "message": "Privacy Guard Blocked: Supplier draft contains internal pricing, bps, policy limits, or approval references. Remove sensitive text before approving.",
                    })
                    return

            entry = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
                "q": qid,
                "target": target,
                "decision": decision,
                "simulated": True,
            }
            STATE.review_audit.append(entry)
            if len(STATE.review_audit) > 20:
                STATE.review_audit = STATE.review_audit[-20:]
            self._send_json({
                "ok": True,
                "privacy_blocked": False,
                "message": f"Simulated {decision} recorded for {target} (never auto-sent).",
                "audit": STATE.review_audit[-5:],
            })
            return

        self._send_json({"error": "Not found"}, 404)


def main() -> None:
    port = int((__import__("os").environ.get("PORT")) or "8000")
    server = ThreadingHTTPServer(("127.0.0.1", port), DemoHandler)
    print(f"WorkElate Chief Demo listening at http://127.0.0.1:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
