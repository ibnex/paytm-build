"""Core indexed temporal decision engine for WorkElate Renewal (Problem 2).

Pure Python 3.9+ standard library. Zero LLM calls, zero hallucinations,
O(1) duplicate event deduplication, and incremental per-room/per-task updates.
"""
from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

IST = timezone(timedelta(hours=5, minutes=30))
TABLES = [
    "access",
    "chat",
    "documents",
    "handoffs",
    "mail",
    "policy",
    "reminders",
    "signoffs",
    "staff",
    "tasks",
]

_RE_LOT = re.compile(r"Schedule\s+([A-Za-z0-9_-]+)\.")
_RE_SENDER = re.compile(r"Only offers from\s+(\S+)\s+count\.")
_RE_DESK_CUTOFF = re.compile(r"Write to\s+(\S+)\s+before\s+(\S+)\s+to keep")
_RE_INR = re.compile(r"INR\s*([0-9,]+)")


def parse_ts(iso_str: Optional[str]) -> Optional[int]:
    if not iso_str:
        return None
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return int(dt.timestamp())


def fmt_ist(ts: Optional[int]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%dT%H:%M+05:30")


def _parse_amount(amt_str: str) -> int:
    m = _RE_INR.search(amt_str)
    if m:
        return int(m.group(1).replace(",", ""))
    digits = re.sub(r"[^0-9]", "", amt_str)
    return int(digits) if digits else 0


def _annualise(amount: int, term: str) -> int:
    t = term.strip().lower()
    if t == "month":
        return amount * 12
    return amount


def parse_doc_fields(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Pre-parse document timestamps, clauses, and pricing lines once on load."""
    kind = doc.get("kind")
    text = doc.get("text") or ""
    items: Dict[str, Tuple[int, str]] = {}
    for line in text.splitlines():
        if "|" in line:
            parts = [p.strip() for p in line.split("|")]
            if len(parts) == 3:
                label = parts[0]
                amt = _parse_amount(parts[1])
                term = parts[2].lower()
                items[label] = (amt, term)

    parsed: Dict[str, Any] = {
        "raw": doc,
        "id": doc["id"],
        "org": doc["org"],
        "room": doc["room"],
        "kind": kind,
        "status": doc.get("status"),
        "parent": doc.get("parent"),
        "series": doc.get("series"),
        "revision": doc.get("revision"),
        "lot": doc.get("lot"),
        "at_ts": parse_ts(doc.get("at")),
        "eff_ts": parse_ts(doc.get("effective")),
        "access_ends_ts": parse_ts(doc.get("access_ends")),
        "items": items,
    }

    if kind == "agreement":
        m_lot = _RE_LOT.search(text)
        m_sender = _RE_SENDER.search(text)
        m_dc = _RE_DESK_CUTOFF.search(text)
        parsed["contract_lot"] = parsed["lot"] or (m_lot.group(1) if m_lot else None)
        parsed["supplier_sender"] = m_sender.group(1).lower() if m_sender else None
        parsed["desk"] = m_dc.group(1).lower() if m_dc else None
        parsed["cutoff_str"] = m_dc.group(2) if m_dc else None
        parsed["cutoff_ts"] = parse_ts(m_dc.group(2)) if m_dc else None
        fleet_amt, fleet_term = items.get("Fleet", (0, "year"))
        parsed["original"] = _annualise(fleet_amt, fleet_term)
    elif kind == "amendment":
        sb_amt, sb_term = items.get("Standby vehicles", (0, "month"))
        sc_amt, sc_term = items.get("Service credit", (0, "month"))
        parsed["standby"] = _annualise(sb_amt, sb_term)
        parsed["service_credit"] = _annualise(sc_amt, sc_term)
    elif kind == "quotation":
        f_amt, f_term = items.get("Fleet", (0, "year"))
        d_amt, d_term = items.get("Dispatch", (0, "month"))
        m_amt, _ = items.get("Mobilisation", (0, "once"))
        parsed["annual"] = _annualise(f_amt, f_term) + _annualise(d_amt, d_term)
        parsed["mobilisation"] = m_amt

    return parsed


def _latest_le(series: List[Tuple[int, Any]], ts: int) -> Optional[Any]:
    """Binary search for the latest record with record_ts <= ts."""
    if not series:
        return None
    # series elements are (at_ts, seq, record); use tuple key comparison cleanly
    lo, hi = 0, len(series) - 1
    ans = -1
    while lo <= hi:
        mid = (lo + hi) // 2
        if series[mid][0] <= ts:
            ans = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return series[ans][1] if ans >= 0 else None


def _insert_sorted(series: List[Tuple[int, Dict[str, Any]]], ts: int, rec: Dict[str, Any]) -> None:
    if not series or ts >= series[-1][0]:
        series.append((ts, rec))
        return
    # Insert maintaining stable chronological order for equal timestamps
    idx = 0
    while idx < len(series) and series[idx][0] <= ts:
        idx += 1
    series.insert(idx, (ts, rec))


def _round_bps(increase: int, current: int) -> int:
    val = (Decimal(10000) * Decimal(increase)) / Decimal(current)
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


class RenewalIndex:
    """Partitioned temporal index supporting batch load, fast queries, and O(1) incremental events."""

    def __init__(self, track_rooms: bool = False) -> None:
        self.track_rooms = track_rooms
        self.seen: Dict[Tuple[str, str], bool] = {}

        self.tasks_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.access_by_key: Dict[Tuple[str, str, str], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)

        self.docs_by_id: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        self.amends_by_parent: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
        self.quotes_by_parent_lot: Dict[Tuple[str, str, str, str], List[Dict[str, Any]]] = defaultdict(list)

        self.received_mail_by_doc: Dict[Tuple[str, str, str], List[Tuple[int, str, str]]] = defaultdict(list)
        self.delivered_mail_by_desk: Dict[Tuple[str, str, str], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)

        self.policy_by_room: Dict[Tuple[str, str], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
        self.signoffs_by_quote_by: Dict[Tuple[str, str, str, str], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
        self.chat_by_writer_link: Dict[Tuple[str, str, str, str], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)

        self.handoffs_by_task: Dict[Tuple[str, str, str], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
        self.reminders_by_task: Dict[Tuple[str, str, str], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)

        self.staff_by_id: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.staff_by_email: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.leads_by_org: Dict[str, set] = defaultdict(set)

        # Optional room-level archive for demo UI & trap explanation
        self.room_records: Dict[Tuple[str, str], Dict[str, List[Dict[str, Any]]]] = defaultdict(
            lambda: defaultdict(list)
        )

    @classmethod
    def from_folder(cls, folder: Path, track_rooms: bool = False) -> "RenewalIndex":
        idx = cls(track_rooms=track_rooms)
        for table in TABLES:
            p = folder / f"{table}.jsonl"
            if not p.exists():
                continue
            with p.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        idx.apply_event(table, json.loads(line))
        return idx

    @classmethod
    def from_tables(cls, tables: Dict[str, Iterable[Dict[str, Any]]], track_rooms: bool = False) -> "RenewalIndex":
        idx = cls(track_rooms=track_rooms)
        for table in TABLES:
            for rec in tables.get(table, ()):
                idx.apply_event(table, rec)
        return idx

    def apply_event(self, table: str, rec: Dict[str, Any]) -> Dict[str, Any]:
        """Idempotently apply a single record update. Returns duplicate status and affected keys."""
        rec_id = rec.get("id")
        if rec_id is not None:
            dedup_key = (table, rec_id)
            if dedup_key in self.seen:
                return {"duplicate": True, "table": table, "id": rec_id}
            self.seen[dedup_key] = True

        org = rec["org"]
        room = rec.get("room")
        if self.track_rooms and room is not None:
            self.room_records[(org, room)][table].append(rec)

        if table == "staff":
            self.staff_by_id[(org, rec["id"])] = rec
            self.staff_by_email[(org, rec["email"].lower())] = rec
            if rec.get("role") == "lead":
                self.leads_by_org[org].add(rec["id"])
            return {"duplicate": False, "table": table, "id": rec_id}

        at_ts = parse_ts(rec.get("at")) or 0

        if table == "tasks":
            r = dict(rec, at_ts=at_ts, due_ts=parse_ts(rec.get("due")))
            self.tasks_by_key[(org, rec["id"])] = r
        elif table == "access":
            _insert_sorted(self.access_by_key[(org, room, rec["viewer"])], at_ts, rec)
        elif table == "documents":
            p = parse_doc_fields(rec)
            self.docs_by_id[(org, room, rec["id"])] = p
            if p["kind"] == "amendment" and p["parent"]:
                self.amends_by_parent[(org, room, p["parent"])].append(p)
            elif p["kind"] == "quotation" and p["parent"] and p["lot"]:
                self.quotes_by_parent_lot[(org, room, p["parent"], p["lot"])].append(p)
        elif table == "mail":
            delivery = rec.get("delivery")
            sender = (rec.get("sender") or "").lower()
            to = (rec.get("to") or "").lower()
            if delivery == "received":
                for doc_id in rec.get("files") or ():
                    self.received_mail_by_doc[(org, room, doc_id)].append((at_ts, sender, rec["id"]))
            elif delivery == "delivered":
                r = dict(rec, at_ts=at_ts, sender_l=sender, to_l=to)
                _insert_sorted(self.delivered_mail_by_desk[(org, room, to)], at_ts, r)
        elif table == "policy":
            _insert_sorted(self.policy_by_room[(org, room)], at_ts, rec)
        elif table == "signoffs":
            _insert_sorted(self.signoffs_by_quote_by[(org, room, rec["quote"], rec["by"])], at_ts, rec)
        elif table == "chat":
            if rec.get("link"):
                _insert_sorted(self.chat_by_writer_link[(org, room, rec["writer"], rec["link"])], at_ts, rec)
        elif table == "handoffs":
            if rec.get("status") == "accepted":
                _insert_sorted(self.handoffs_by_task[(org, room, rec["task"])], at_ts, rec)
        elif table == "reminders":
            r = dict(rec, at_ts=at_ts, due_ts=parse_ts(rec.get("due")))
            _insert_sorted(self.reminders_by_task[(org, room, rec["task"])], at_ts, r)

        return {"duplicate": False, "table": table, "id": rec_id, "org": org, "room": room}

    def answer_question(self, q: Dict[str, Any], include_trace: bool = False) -> Dict[str, Any]:
        """Compute the 5 required decision groups at question timestamp q['at']."""
        org = q["org"]
        viewer = q["viewer"]
        task_id = q["task"]
        q_at = parse_ts(q["at"])
        assert q_at is not None

        task = self.tasks_by_key.get((org, task_id))
        if not task or task["at_ts"] > q_at:
            return self._empty_answer(include_trace, reason="Task missing or not created by question time.")

        room = task["room"]
        access_rec = _latest_le(self.access_by_key.get((org, room, viewer), []), q_at)
        if not access_rec or access_rec.get("state") != "grant":
            return self._empty_answer(
                include_trace,
                reason="Access denied: this viewer does not have an active room grant at the selected time.",
                access_rec=access_rec,
            )

        # 1. AGREEMENT
        contract = self.docs_by_id.get((org, room, task["source"]))
        if not contract:
            return self._empty_answer(include_trace, reason="Source contract missing.")

        lot = contract["contract_lot"]
        supplier_sender = contract["supplier_sender"]
        desk = contract["desk"]
        cutoff_ts = contract["cutoff_ts"]
        original = contract["original"]

        latest_by_series: Dict[str, Dict[str, Any]] = {}
        for am in self.amends_by_parent.get((org, room, contract["id"]), ()):
            if am["status"] != "signed":
                continue
            if am["at_ts"] > q_at or am["eff_ts"] > q_at:
                continue
            if am["access_ends_ts"] is not None and q_at >= am["access_ends_ts"]:
                continue
            ser = am["series"] or am["id"]
            prev = latest_by_series.get(ser)
            if prev is None or am["at_ts"] >= prev["at_ts"]:
                latest_by_series[ser] = am

        chosen_amends = list(latest_by_series.values())
        riders = sorted(am["id"] for am in chosen_amends)
        current = original + sum(am["standby"] for am in chosen_amends) - sum(am["service_credit"] for am in chosen_amends)

        agreement_out = {
            "source": contract["id"],
            "riders": riders,
            "lot": lot,
            "desk": desk,
            "cutoff": fmt_ist(cutoff_ts),
            "original": original,
            "current": current,
        }

        # 2. PRICE
        best_quote = None
        best_letter_id = None
        best_letter_ts = -1
        for qt in self.quotes_by_parent_lot.get((org, room, contract["id"], lot), ()):
            if qt["status"] != "issued":
                continue
            if qt["at_ts"] > q_at or qt["eff_ts"] > q_at:
                continue
            if qt["access_ends_ts"] is not None and q_at >= qt["access_ends_ts"]:
                continue
            # Must appear in files on a received email from authorised supplier_sender by q_at
            qual_mails = [
                (m_ts, m_id)
                for m_ts, m_sender, m_id in self.received_mail_by_doc.get((org, room, qt["id"]), ())
                if m_ts <= q_at and m_sender == supplier_sender
            ]
            if not qual_mails:
                continue
            latest_mail_ts, latest_mail_id = max(qual_mails, key=lambda x: (x[0], x[1]))
            rev = qt["revision"] if qt["revision"] is not None else -1
            if best_quote is None:
                best_quote, best_letter_id, best_letter_ts = qt, latest_mail_id, latest_mail_ts
            else:
                best_rev = best_quote["revision"] if best_quote["revision"] is not None else -1
                if (rev, qt["at_ts"]) > (best_rev, best_quote["at_ts"]):
                    best_quote, best_letter_id, best_letter_ts = qt, latest_mail_id, latest_mail_ts

        annual = best_quote["annual"]
        increase = annual - current
        year_one = annual + best_quote["mobilisation"]
        bps = _round_bps(increase, current)

        price_out = {
            "quote": best_quote["id"],
            "letter": best_letter_id,
            "annual": annual,
            "increase": increase,
            "bps": bps,
            "year_one": year_one,
        }

        # 3. APPROVAL
        policy = _latest_le(self.policy_by_room.get((org, room), []), q_at)
        over_limit = (10000 * increase > policy["max_bps"] * current) or (year_one > policy["year_one_limit"])

        vp_vote = _latest_le(self.signoffs_by_quote_by.get((org, room, best_quote["id"], policy["vp"]), []), q_at)
        fin_vote = _latest_le(self.signoffs_by_quote_by.get((org, room, best_quote["id"], policy["finance"]), []), q_at)

        fin_ok = fin_vote is not None and fin_vote.get("decision") == "cleared"
        if over_limit:
            vp_ok = vp_vote is not None and vp_vote.get("decision") == "exception"
        else:
            vp_ok = vp_vote is not None and vp_vote.get("decision") in ("approved", "exception")
        cleared = bool(fin_ok and vp_ok)

        vp_chat = _latest_le(self.chat_by_writer_link.get((org, room, policy["vp"], task["id"]), []), q_at)
        paused = bool(vp_chat and (vp_chat.get("text") or "").startswith("Pause supplier contact"))

        approval_out = {
            "instruction": vp_chat["id"] if vp_chat else None,
            "paused": paused,
            "policy": policy["id"],
            "vp": vp_vote["id"] if vp_vote else None,
            "finance": fin_vote["id"] if fin_vote else None,
            "over_limit": over_limit,
            "cleared": cleared,
        }

        # 4. FOLLOWUP
        handoff_series = self.handoffs_by_task.get((org, room, task["id"]), [])
        cur_handoff = _latest_le(handoff_series, q_at)
        owner = cur_handoff["to"] if cur_handoff else task["owner"]
        handoff_id = cur_handoff["id"] if cur_handoff else None

        prefix = f"HOLD {lot} / "
        receipt_rec = None
        for m_ts, m in self.delivered_mail_by_desk.get((org, room, desk), ()):
            if m_ts > q_at or m_ts >= cutoff_ts:
                break
            if m_ts < task["at_ts"]:
                continue
            if not (m.get("body") or "").startswith(prefix):
                continue
            sender_staff = self.staff_by_email.get((org, m["sender_l"]))
            if not sender_staff:
                continue
            # Authorised if sender is owner at m_ts, or procurement lead (viewer / lead role)
            h_at_mail = _latest_le(handoff_series, m_ts)
            owner_at_mail = h_at_mail["to"] if h_at_mail else task["owner"]
            if sender_staff["id"] == owner_at_mail or sender_staff["id"] == viewer or sender_staff.get("role") == "lead":
                receipt_rec = m
                break

        due_ts = task["due_ts"]
        if receipt_rec is not None:
            state = "kept" if receipt_rec["at_ts"] <= due_ts else "late"
        elif q_at >= cutoff_ts:
            state = "expired"
        elif q_at > due_ts:
            state = "overdue"
        else:
            state = "open"

        followup_out = {
            "owner": owner,
            "handoff": handoff_id,
            "due": fmt_ist(due_ts),
            "state": state,
            "receipt": receipt_rec["id"] if receipt_rec else None,
        }

        # 5. NEXT & IDEMPOTENT REMINDER
        if receipt_rec is not None:
            action = "closed"
        elif q_at >= cutoff_ts:
            action = "escalate"
        elif paused:
            action = "pause_contact"
        elif cleared:
            action = "review_price"
        else:
            action = "request_hold"

        latest_rem = _latest_le(self.reminders_by_task.get((org, room, task["id"]), []), q_at)
        ledger = latest_rem["id"] if latest_rem else None
        live_rem = latest_rem if (latest_rem and latest_rem.get("status") == "open") else None

        if receipt_rec is not None or q_at >= cutoff_ts:
            ring_ts = None
            reminder_op = "cancel" if live_rem else "none"
        else:
            ring_ts = due_ts - 900
            if not live_rem:
                reminder_op = "create"
            elif live_rem.get("owner") == owner and live_rem.get("due_ts") == ring_ts:
                reminder_op = "keep"
            else:
                reminder_op = "replace"

        next_out = {
            "action": action,
            "reminder": reminder_op,
            "ring": fmt_ist(ring_ts),
            "ledger": ledger,
        }

        out: Dict[str, Any] = {
            "agreement": agreement_out,
            "price": price_out,
            "approval": approval_out,
            "followup": followup_out,
            "next": next_out,
        }

        if include_trace:
            out["_trace"] = self._build_trace(
                q=q,
                q_at=q_at,
                org=org,
                room=room,
                task=task,
                contract=contract,
                chosen_amends=chosen_amends,
                best_quote=best_quote,
                best_letter_id=best_letter_id,
                policy=policy,
                vp_vote=vp_vote,
                fin_vote=fin_vote,
                vp_chat=vp_chat,
                receipt_rec=receipt_rec,
                owner=owner,
                result=out,
            )

        return out

    def _empty_answer(
        self,
        include_trace: bool,
        reason: str,
        access_rec: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        res: Dict[str, Any] = {
            "agreement": None,
            "price": None,
            "approval": None,
            "followup": None,
            "next": None,
        }
        if include_trace:
            res["_trace"] = {
                "authorized": False,
                "reason": reason,
                "access_record": access_rec,
                "traps_rejected": [],
                "room_timeline": {},
                "drafts": {
                    "internal_reminder": None,
                    "supplier_draft": None,
                },
            }
        return res

    def _build_trace(
        self,
        *,
        q: Dict[str, Any],
        q_at: int,
        org: str,
        room: str,
        task: Dict[str, Any],
        contract: Dict[str, Any],
        chosen_amends: List[Dict[str, Any]],
        best_quote: Dict[str, Any],
        best_letter_id: str,
        policy: Dict[str, Any],
        vp_vote: Optional[Dict[str, Any]],
        fin_vote: Optional[Dict[str, Any]],
        vp_chat: Optional[Dict[str, Any]],
        receipt_rec: Optional[Dict[str, Any]],
        owner: str,
        result: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Collect supporting evidence, rejected misleading traps, and sanitized drafts for Demo UI."""
        room_recs = self.room_records.get((org, room), {})
        traps: List[Dict[str, str]] = []

        # 1. Draft / superseded / expired docs in room visible by q_at
        chosen_amend_ids = {a["id"] for a in chosen_amends}
        for d in room_recs.get("documents", ()):
            d_at = parse_ts(d.get("at")) or 0
            if d_at > q_at:
                continue
            if d["id"] == contract["id"] or d["id"] in chosen_amend_ids or d["id"] == best_quote["id"]:
                continue
            if d.get("kind") == "amendment" and d.get("parent") == contract["id"]:
                if d.get("status") != "signed":
                    traps.append({
                        "id": d["id"],
                        "category": "Document (Draft Amendment)",
                        "title": d.get("title") or d["id"],
                        "reason": f"Status is '{d.get('status')}', not 'signed'. Ignored.",
                    })
                elif (parse_ts(d.get("effective")) or 0) > q_at:
                    traps.append({
                        "id": d["id"],
                        "category": "Document (Future Effective Date)",
                        "title": d.get("title") or d["id"],
                        "reason": f"Effective at {d.get('effective')} (after question clock). Ignored.",
                    })
                else:
                    traps.append({
                        "id": d["id"],
                        "category": "Document (Superseded Rider)",
                        "title": d.get("title") or d["id"],
                        "reason": f"Superseded by newer signed Rider {d.get('series')}.",
                    })
            elif d.get("kind") == "quotation" and d.get("parent") == contract["id"]:
                ae = parse_ts(d.get("access_ends"))
                if ae is not None and q_at >= ae:
                    traps.append({
                        "id": d["id"],
                        "category": "Quotation (Access Ended)",
                        "title": d.get("title") or d["id"],
                        "reason": f"Blocked at access_ends ({d.get('access_ends')}) even if attached to email.",
                    })
                elif d.get("status") != "issued":
                    traps.append({
                        "id": d["id"],
                        "category": "Quotation (Unissued Draft)",
                        "title": d.get("title") or d["id"],
                        "reason": f"Status is '{d.get('status')}', not 'issued'.",
                    })

        # Helper to resolve any task/document ID into a clean human-readable title
        def _resolve_link_title(link_id: Optional[str]) -> str:
            if not link_id:
                return "Other Item"
            t_obj = self.tasks_by_key.get((org, link_id))
            if t_obj and t_obj.get("title"):
                return t_obj["title"]
            d_obj = self.docs_by_id.get((org, room, link_id))
            if d_obj and d_obj["raw"].get("title"):
                return d_obj["raw"]["title"]
            return "Other Document / Shift"

        vp_staff_pre = self.staff_by_id.get((org, policy["vp"]), {})
        vp_policy_name = vp_staff_pre.get("name", "Policy VP")
        this_task_title = task.get("title") or "this reservation task"

        # 2. Misleading chats (wrong task link or lookalike VP)
        for c in room_recs.get("chat", ()):
            if (parse_ts(c.get("at")) or 0) > q_at:
                continue
            txt = c.get("text") or ""
            writer = self.staff_by_id.get((org, c.get("writer")), {})
            w_name = writer.get("name", "Team Member")
            if c.get("link") != task["id"]:
                if any(k in txt.lower() for k in ("done", "approved", "pause")):
                    other_title = _resolve_link_title(c.get("link"))
                    traps.append({
                        "id": c["id"],
                        "category": "Chat (Wrong Task / Document)",
                        "title": f"{w_name}: \"{txt}\"",
                        "reason": f"Linked to '{other_title}', NOT '{this_task_title}'.",
                    })
            elif c.get("writer") != policy["vp"] and ("pause" in txt.lower() or "approved" in txt.lower()):
                traps.append({
                    "id": c["id"],
                    "category": "Chat (Lookalike / Non-Policy Author)",
                    "title": f"{w_name}: \"{txt}\"",
                    "reason": f"Sent by a lookalike author, NOT the active room policy VP ({vp_policy_name}).",
                })

        # 3. Non-qualifying mail (bounced, draft, wrong recipient, missing HOLD prefix, or unauthorized sender)
        lot = contract["contract_lot"]
        desk = contract["desk"]
        for m in room_recs.get("mail", ()):
            if (parse_ts(m.get("at")) or 0) > q_at:
                continue
            deliv = m.get("delivery")
            to_l = (m.get("to") or "").lower()
            body = m.get("body") or ""
            if deliv in ("bounced", "draft") and (body.startswith("HOLD ") or to_l == desk):
                traps.append({
                    "id": m["id"],
                    "category": f"Mail ({deliv.title()})",
                    "title": f"To {m.get('to')}: {m.get('subject')}",
                    "reason": f"Delivery status is '{deliv}'; only 'delivered' to {desk} counts.",
                })
            elif deliv == "delivered" and (not receipt_rec or m["id"] != receipt_rec["id"]) and (body.startswith("HOLD ") or to_l == desk):
                if to_l != desk or not body.startswith(f"HOLD {lot} / "):
                    traps.append({
                        "id": m["id"],
                        "category": "Mail (Wrong Desk or Lot Code)",
                        "title": f"To {m.get('to')}: {body.splitlines()[0][:55]}",
                        "reason": f"Must go to {desk} and start with 'HOLD {lot} / '.",
                    })
                else:
                    st = self.staff_by_email.get((org, (m.get("sender") or "").lower()))
                    s_label = f"{st['name']} ({st.get('role', 'staff')})" if st else (m.get("sender") or "sender")
                    traps.append({
                        "id": m["id"],
                        "category": "Mail (Unauthorized Sender)",
                        "title": f"From {s_label}: {body.splitlines()[0][:55]}",
                        "reason": "Only the assigned task owner (at delivery time) or procurement lead can exercise the HOLD clause.",
                    })

        # Visible room timeline filtered strictly <= q_at
        def vis(tbl: str) -> List[Dict[str, Any]]:
            items = [r for r in room_recs.get(tbl, ()) if (parse_ts(r.get("at")) or 0) <= q_at]
            return sorted(items, key=lambda x: parse_ts(x.get("at")) or 0)

        def _staff_meta(sid: Optional[str]) -> Tuple[str, str]:
            st = self.staff_by_id.get((org, sid or ""), {})
            return st.get("name", sid or ""), st.get("role", "staff")

        enriched_chats = []
        for c in vis("chat"):
            w_name, w_role = _staff_meta(c.get("writer"))
            enriched_chats.append(dict(
                c,
                writer_name=w_name,
                writer_role=w_role,
                is_policy_vp=(c.get("writer") == policy["vp"]),
                is_this_task=(c.get("link") == task["id"]),
                link_title=_resolve_link_title(c.get("link")),
            ))

        enriched_tasks = []
        for t_rec in vis("tasks"):
            o_name, o_role = _staff_meta(t_rec.get("owner"))
            enriched_tasks.append(dict(t_rec, owner_name=o_name, owner_role=o_role))

        enriched_handoffs = []
        for h_rec in vis("handoffs"):
            to_name, to_role = _staff_meta(h_rec.get("to"))
            h_task = self.tasks_by_key.get((org, h_rec.get("task") or ""))
            enriched_handoffs.append(dict(
                h_rec,
                to_name=to_name,
                to_role=to_role,
                task_title=h_task.get("title") if h_task else h_rec.get("task"),
            ))

        enriched_mail = []
        for m_rec in vis("mail"):
            st = self.staff_by_email.get((org, (m_rec.get("sender") or "").lower()))
            enriched_mail.append(dict(m_rec, sender_name=st.get("name") if st else None))

        owner_staff = self.staff_by_id.get((org, owner), {})
        viewer_staff = self.staff_by_id.get((org, q["viewer"]), {})
        vp_staff = self.staff_by_id.get((org, policy["vp"]), {})
        fin_staff = self.staff_by_id.get((org, policy["finance"]), {})

        nxt = result["next"]
        fup = result["followup"]
        prc = result["price"]
        agr = result["agreement"]
        app = result["approval"]

        # Internal reminder (private — internal metrics allowed, clean multi-line human-readable format)
        contract_title = contract["raw"].get("title") or "Signed Contract"
        quote_title = best_quote["raw"].get("title") or "Supplier Quote"
        internal_msg = (
            f"Owner: {owner_staff.get('name', 'Assigned Buyer')} | Status: {fup['state']} | Next Action: {nxt['action']}\n"
            f"Reminder: {nxt['reminder']} (Ring: {nxt['ring'] or 'none'})\n"
            f"Contract: {contract_title} (Lot {agr['lot']})\n"
            f"Quote: {quote_title} — Annual ₹{prc['annual']:,} (+₹{prc['increase']:,} / {prc['bps']} bps), Year-1 ₹{prc['year_one']:,}\n"
            f"Policy: Over Limit={'Yes' if app['over_limit'] else 'No'} | Cleared={'Yes' if app['cleared'] else 'No'} | VP Paused={'Yes' if app['paused'] else 'No'}"
        )

        # Sanitized supplier draft (STRICTLY NO internal prices, limits, approvals, or notes)
        if nxt["action"] == "closed":
            supplier_draft = f"[NO SUPPLIER DRAFT NEEDED] Valid HOLD confirmation already delivered to {agr['desk']}."
        elif nxt["action"] == "escalate":
            supplier_draft = f"[CUT-OFF MISSED] Supplier booking window closed at {agr['cutoff']}. Escalate internally before contacting {agr['desk']}."
        elif nxt["action"] == "pause_contact":
            supplier_draft = f"[SUPPLIER CONTACT PAUSED] VP paused supplier contact. Resolve internally before messaging {agr['desk']}."
        else:
            supplier_draft = (
                f"HOLD {agr['lot']} / Capacity reservation confirmation\n"
                f"To: {agr['desk']}\n\n"
                f"Please hold the scheduled capacity under schedule {agr['lot']} until the extended hold deadline per our signed agreement. "
                f"This message reserves capacity only; any commercial tariff revisions remain subject to separate formal signatures."
            )

        return {
            "authorized": True,
            "viewer_name": viewer_staff.get("name", q["viewer"]),
            "owner_name": owner_staff.get("name", owner),
            "vp_name": vp_staff.get("name", policy["vp"]),
            "finance_name": fin_staff.get("name", policy["finance"]),
            "room": room,
            "task_title": task.get("title"),
            "task_summary": task.get("summary"),
            "supporting_ids": {
                "contract": contract["id"],
                "riders": [a["id"] for a in chosen_amends],
                "quote": best_quote["id"],
                "letter": best_letter_id,
                "policy": policy["id"],
                "vp_signoff": vp_vote["id"] if vp_vote else None,
                "finance_signoff": fin_vote["id"] if fin_vote else None,
                "vp_instruction": vp_chat["id"] if vp_chat else None,
                "receipt": receipt_rec["id"] if receipt_rec else None,
            },
            "labels": {
                "contract_title": contract["raw"].get("title") or contract["id"],
                "riders": [
                    {
                        "id": a["id"],
                        "title": a["raw"].get("title") or a["id"],
                        "series": a.get("series"),
                        "standby": a.get("standby", 0),
                        "service_credit": a.get("service_credit", 0),
                    }
                    for a in chosen_amends
                ],
                "quote_title": best_quote["raw"].get("title") or best_quote["id"],
                "vp_decision": vp_vote.get("decision") if vp_vote else "pending",
                "finance_decision": fin_vote.get("decision") if fin_vote else "pending",
                "policy_max_bps": policy.get("max_bps"),
                "policy_year_one_limit": policy.get("year_one_limit"),
            },
            "traps_rejected": traps[:10],
            "room_timeline": {
                "tasks": enriched_tasks,
                "mail": enriched_mail,
                "chat": enriched_chats,
                "documents": [
                    {k: v for k, v in d.items() if k != "text"} | {"text_preview": (d.get("text") or "")[:240]}
                    for d in vis("documents")
                ],
                "signoffs": vis("signoffs"),
                "handoffs": enriched_handoffs,
                "reminders": vis("reminders"),
            },
            "drafts": {
                "internal_reminder": internal_msg,
                "supplier_draft": supplier_draft,
            },
        }
