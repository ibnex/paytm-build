"""Naive full-scan baseline for WorkElate Renewal (Problem 2).

Reads raw JSONL tables into flat lists and scans linearly per question
with no room/task partitioning or pre-parsed indexes, for apples-to-apples
performance benchmarking against the indexed RenewalIndex engine.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from engine import TABLES, _round_bps, fmt_ist, parse_doc_fields, parse_ts


def load_raw(folder: Path) -> Dict[str, List[Dict[str, Any]]]:
    data: Dict[str, List[Dict[str, Any]]] = {}
    for t in TABLES:
        p = folder / f"{t}.jsonl"
        rows = []
        if p.exists():
            with p.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        rows.append(json.loads(line))
        data[t] = rows
    return data


def answer_naive(q: Dict[str, Any], data: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    org = q["org"]
    viewer = q["viewer"]
    task_id = q["task"]
    q_at = parse_ts(q["at"])
    assert q_at is not None

    task = None
    for t in data["tasks"]:
        if t["org"] == org and t["id"] == task_id and parse_ts(t["at"]) <= q_at:
            task = t
    if not task:
        return {"agreement": None, "price": None, "approval": None, "followup": None, "next": None}

    room = task["room"]
    acc = None
    acc_ts = -1
    for a in data["access"]:
        if a["org"] == org and a["room"] == room and a["viewer"] == viewer:
            ts = parse_ts(a["at"]) or 0
            if ts <= q_at and ts >= acc_ts:
                acc_ts, acc = ts, a
    if not acc or acc["state"] != "grant":
        return {"agreement": None, "price": None, "approval": None, "followup": None, "next": None}

    # Linear scan for contract & amendments
    contract = None
    for d in data["documents"]:
        if d["org"] == org and d["room"] == room and d["id"] == task["source"]:
            contract = parse_doc_fields(d)
            break
    lot = contract["contract_lot"]
    supplier_sender = contract["supplier_sender"]
    desk = contract["desk"]
    cutoff_ts = contract["cutoff_ts"]
    original = contract["original"]

    by_series: Dict[str, Dict[str, Any]] = {}
    for d in data["documents"]:
        if d["org"] == org and d["room"] == room and d["kind"] == "amendment" and d.get("parent") == contract["id"]:
            am = parse_doc_fields(d)
            if am["status"] != "signed" or am["at_ts"] > q_at or am["eff_ts"] > q_at:
                continue
            if am["access_ends_ts"] is not None and q_at >= am["access_ends_ts"]:
                continue
            ser = am["series"] or am["id"]
            if ser not in by_series or am["at_ts"] >= by_series[ser]["at_ts"]:
                by_series[ser] = am
    chosen = list(by_series.values())
    current = original + sum(a["standby"] for a in chosen) - sum(a["service_credit"] for a in chosen)

    # Linear scan for quotes & received mail
    best_q = None
    best_letter = None
    for d in data["documents"]:
        if d["org"] == org and d["room"] == room and d["kind"] == "quotation" and d.get("parent") == contract["id"] and d.get("lot") == lot:
            qt = parse_doc_fields(d)
            if qt["status"] != "issued" or qt["at_ts"] > q_at or qt["eff_ts"] > q_at:
                continue
            if qt["access_ends_ts"] is not None and q_at >= qt["access_ends_ts"]:
                continue
            qual = []
            for m in data["mail"]:
                if m["org"] == org and m["room"] == room and m.get("delivery") == "received":
                    mts = parse_ts(m["at"]) or 0
                    if mts <= q_at and (m.get("sender") or "").lower() == supplier_sender and qt["id"] in (m.get("files") or ()):
                        qual.append((mts, m["id"]))
            if not qual:
                continue
            _, ltr = max(qual)
            if best_q is None or (qt["revision"] or -1, qt["at_ts"]) > (best_q["revision"] or -1, best_q["at_ts"]):
                best_q, best_letter = qt, ltr

    annual = best_q["annual"]
    increase = annual - current
    year_one = annual + best_q["mobilisation"]
    bps = _round_bps(increase, current)

    # Policy, signoffs, chat
    policy = None
    pol_ts = -1
    for p in data["policy"]:
        if p["org"] == org and p["room"] == room:
            ts = parse_ts(p["at"]) or 0
            if ts <= q_at and ts >= pol_ts:
                pol_ts, policy = ts, p

    over_limit = (10000 * increase > policy["max_bps"] * current) or (year_one > policy["year_one_limit"])
    vp_vote, vp_ts = None, -1
    fin_vote, fin_ts = None, -1
    for s in data["signoffs"]:
        if s["org"] == org and s["room"] == room and s["quote"] == best_q["id"]:
            ts = parse_ts(s["at"]) or 0
            if ts <= q_at:
                if s["by"] == policy["vp"] and ts >= vp_ts:
                    vp_ts, vp_vote = ts, s
                if s["by"] == policy["finance"] and ts >= fin_ts:
                    fin_ts, fin_vote = ts, s
    fin_ok = fin_vote is not None and fin_vote["decision"] == "cleared"
    vp_ok = vp_vote is not None and (vp_vote["decision"] == "exception" if over_limit else vp_vote["decision"] in ("approved", "exception"))
    cleared = bool(fin_ok and vp_ok)

    vp_chat, chat_ts = None, -1
    for c in data["chat"]:
        if c["org"] == org and c["room"] == room and c["writer"] == policy["vp"] and c["link"] == task["id"]:
            ts = parse_ts(c["at"]) or 0
            if ts <= q_at and ts >= chat_ts:
                chat_ts, vp_chat = ts, c
    paused = bool(vp_chat and (vp_chat["text"] or "").startswith("Pause supplier contact"))

    # Handoffs & mail
    handoffs = sorted(
        [(parse_ts(h["at"]) or 0, h) for h in data["handoffs"] if h["org"] == org and h["room"] == room and h["task"] == task["id"] and h["status"] == "accepted"],
        key=lambda x: x[0],
    )
    owner = task["owner"]
    handoff_id = None
    for hts, h in handoffs:
        if hts <= q_at:
            owner, handoff_id = h["to"], h["id"]

    staff_email = {(s["org"], s["email"].lower()): s for s in data["staff"]}
    task_at = parse_ts(task["at"]) or 0
    prefix = f"HOLD {lot} / "
    delivered = sorted(
        [(parse_ts(m["at"]) or 0, m) for m in data["mail"] if m["org"] == org and m["room"] == room and m.get("delivery") == "delivered" and (m.get("to") or "").lower() == desk],
        key=lambda x: x[0],
    )
    receipt = None
    receipt_ts = None
    for mts, m in delivered:
        if mts > q_at or mts >= cutoff_ts or mts < task_at:
            continue
        if not (m.get("body") or "").startswith(prefix):
            continue
        st = staff_email.get((org, (m.get("sender") or "").lower()))
        if not st:
            continue
        owner_at_m = task["owner"]
        for hts, h in handoffs:
            if hts <= mts:
                owner_at_m = h["to"]
        if st["id"] == owner_at_m or st["id"] == viewer or st.get("role") == "lead":
            receipt, receipt_ts = m, mts
            break

    due_ts = parse_ts(task["due"]) or 0
    if receipt is not None:
        state = "kept" if receipt_ts <= due_ts else "late"
    elif q_at >= cutoff_ts:
        state = "expired"
    elif q_at > due_ts:
        state = "overdue"
    else:
        state = "open"

    if receipt is not None:
        action = "closed"
    elif q_at >= cutoff_ts:
        action = "escalate"
    elif paused:
        action = "pause_contact"
    elif cleared:
        action = "review_price"
    else:
        action = "request_hold"

    latest_rem, rem_ts = None, -1
    for r in data["reminders"]:
        if r["org"] == org and r["room"] == room and r["task"] == task["id"]:
            ts = parse_ts(r["at"]) or 0
            if ts <= q_at and ts >= rem_ts:
                rem_ts, latest_rem = ts, r
    live = latest_rem if (latest_rem and latest_rem["status"] == "open") else None
    if receipt is not None or q_at >= cutoff_ts:
        ring_ts = None
        rem_op = "cancel" if live else "none"
    else:
        ring_ts = due_ts - 900
        if not live:
            rem_op = "create"
        elif live["owner"] == owner and parse_ts(live["due"]) == ring_ts:
            rem_op = "keep"
        else:
            rem_op = "replace"

    return {
        "agreement": {"source": contract["id"], "riders": sorted(by_series.keys() and [a["id"] for a in chosen]), "lot": lot, "desk": desk, "cutoff": fmt_ist(cutoff_ts), "original": original, "current": current},
        "price": {"quote": best_q["id"], "letter": best_letter, "annual": annual, "increase": increase, "bps": bps, "year_one": year_one},
        "approval": {"instruction": vp_chat["id"] if vp_chat else None, "paused": paused, "policy": policy["id"], "vp": vp_vote["id"] if vp_vote else None, "finance": fin_vote["id"] if fin_vote else None, "over_limit": over_limit, "cleared": cleared},
        "followup": {"owner": owner, "handoff": handoff_id, "due": fmt_ist(due_ts), "state": state, "receipt": receipt["id"] if receipt else None},
        "next": {"action": action, "reminder": rem_op, "ring": fmt_ist(ring_ts), "ledger": latest_rem["id"] if latest_rem else None},
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("-o", "--out", type=Path, default=None)
    args = parser.parse_args()
    data = load_raw(args.folder)
    fh_out = args.out.open("w", encoding="utf-8", newline="\n") if args.out else sys.stdout
    try:
        with (args.folder / "questions.jsonl").open("r", encoding="utf-8") as qf:
            for line in qf:
                if not line.strip():
                    continue
                q = json.loads(line)
                res = answer_naive(q, data)
                res["q"] = q["id"]
                fh_out.write(json.dumps(res, allow_nan=False, separators=(",", ":")) + "\n")
    finally:
        if args.out:
            fh_out.close()


if __name__ == "__main__":
    main()
