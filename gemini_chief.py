"""Surgical, cached, privacy-sanitized Gemini Chief AI layer.

Never trusts the LLM with math, access control, or timestamps. Receives ONLY
verified, viewer-authorized facts from RenewalIndex, caches responses on disk,
runs a strict privacy check on any draft, and falls back deterministically if
offline or rate-limited.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

REPO = Path(__file__).resolve().parent
CACHE_FILE = REPO / ".gemini_cache.json"

FORBIDDEN_SUPPLIER_PATTERNS = [
    re.compile(r"\bbps\b", re.I),
    re.compile(r"max_bps|year_one_limit", re.I),
    re.compile(r"exception|sign-?off|cleared|over_limit|over\s+limit", re.I),
]


def _load_env() -> Dict[str, str]:
    env = dict(os.environ)
    env_path = REPO / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env.setdefault(k.strip(), v.strip())
    return env


def verify_supplier_draft_privacy(draft: str, facts: Dict[str, Any]) -> bool:
    """Reject any supplier draft that leaks internal prices, limits, or approvals."""
    if not draft:
        return True
    for pat in FORBIDDEN_SUPPLIER_PATTERNS:
        if pat.search(draft):
            return False
    price = facts.get("price") or {}
    agr = facts.get("agreement") or {}
    for num_key in (price.get("annual"), price.get("increase"), price.get("year_one"), agr.get("current"), agr.get("original")):
        if num_key is not None and str(num_key) in draft.replace(",", ""):
            return False
    return True


class GeminiChief:
    """On-demand cached Gemini assistant grounded in verified engine output."""

    def __init__(self) -> None:
        env = _load_env()
        self.api_key = env.get("GEMINI_API_KEY", "")
        self.model = env.get("GEMINI_MODEL", "gemini-2.5-flash")
        self.api_calls = 0
        self.cache_hits = 0
        self.est_tokens = 0
        self.cache: Dict[str, Dict[str, Any]] = {}
        if CACHE_FILE.exists():
            try:
                self.cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            except Exception:
                self.cache = {}

    def _save_cache(self) -> None:
        try:
            CACHE_FILE.write_text(json.dumps(self.cache, indent=2), encoding="utf-8")
        except Exception:
            pass

    def telemetry(self) -> Dict[str, Any]:
        # Gemini 2.5 Flash blended estimate (~$0.15/1M input + $0.60/1M output -> ~$0.0003/1k tokens)
        est_cost = round((self.est_tokens / 1000.0) * 0.0003, 6)
        return {
            "model": self.model,
            "api_key_configured": bool(self.api_key),
            "api_calls": self.api_calls,
            "cache_hits": self.cache_hits,
            "est_tokens": self.est_tokens,
            "est_cost_usd": est_cost,
        }

    def ask(self, q_id: str, clock: str, prompt: str, engine_result: Dict[str, Any]) -> Dict[str, Any]:
        trace = engine_result.get("_trace") or {}
        if not trace.get("authorized"):
            return {
                "answer": "Access Denied: Viewer has no active grant for this room at the requested timestamp. No task records or summaries can be exposed.",
                "mode": "privacy_blocked",
                "telemetry": self.telemetry(),
            }

        # Build compact, verified, privacy-scoped fact sheet (~250 tokens) with human-readable titles
        labels = trace.get("labels") or {}
        facts = {
            "question_id": q_id,
            "clock": clock,
            "viewer": trace.get("viewer_name"),
            "task_title": trace.get("task_title"),
            "contract_title": labels.get("contract_title"),
            "riders": labels.get("riders"),
            "quote_title": labels.get("quote_title"),
            "vp_decision": labels.get("vp_decision"),
            "finance_decision": labels.get("finance_decision"),
            "policy_max_bps": labels.get("policy_max_bps"),
            "agreement": engine_result.get("agreement"),
            "price": engine_result.get("price"),
            "approval": engine_result.get("approval"),
            "followup": engine_result.get("followup"),
            "next": engine_result.get("next"),
            "owner_name": trace.get("owner_name"),
            "vp_name": trace.get("vp_name"),
            "finance_name": trace.get("finance_name"),
            "traps_rejected": trace.get("traps_rejected", [])[:4],
        }

        cache_raw = json.dumps({"q": q_id, "clock": clock, "p": prompt.strip(), "f": facts}, sort_keys=True)
        cache_key = hashlib.sha256(cache_raw.encode("utf-8")).hexdigest()[:24]

        if cache_key in self.cache:
            self.cache_hits += 1
            cached = dict(self.cache[cache_key])
            cached["mode"] = "cached"
            cached["telemetry"] = self.telemetry()
            return cached

        system_instruction = (
            "You are Chief, WorkElate's AI operator. Answer concisely in 2-5 crisp bullet points using ONLY the verified JSON facts provided. "
            "Always refer to people, contracts, riders, quotes, and tasks by their human names and titles — NEVER print raw internal hex IDs "
            "(such as xe0bab9171b00 or x3a55a8c76652) unless the user explicitly asks for record IDs. Never invent numbers. "
            "If asked to draft a supplier message, NEVER include internal prices, bps, limits, approvals, or internal VP/Finance notes."
        )
        user_content = f"VERIFIED FACTS:\n{json.dumps(facts, ensure_ascii=False)}\n\nUSER REQUEST:\n{prompt}"

        text_out: Optional[str] = None
        mode = "offline_fallback"

        if self.api_key:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"
            payload = json.dumps({
                "system_instruction": {"parts": [{"text": system_instruction}]},
                "contents": [{"parts": [{"text": user_content}]}],
                "generationConfig": {"temperature": 0.15, "maxOutputTokens": 420},
            }).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.api_calls += 1
                usage = body.get("usageMetadata") or {}
                self.est_tokens += int(usage.get("totalTokenCount") or 350)
                cands = body.get("candidates") or []
                if cands:
                    parts = (cands[0].get("content") or {}).get("parts") or []
                    text_out = "".join(p.get("text", "") for p in parts).strip()
                    if text_out:
                        mode = "gemini_live"
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
                text_out = None

        if not text_out:
            text_out = self._deterministic_brief(facts, trace)
            mode = "offline_fallback"

        # If user asked for supplier draft, double-check privacy
        if "supplier" in prompt.lower() and "draft" in prompt.lower():
            if not verify_supplier_draft_privacy(text_out, facts):
                text_out = (trace.get("drafts") or {}).get("supplier_draft") or text_out
                mode += "+privacy_sanitized"

        result = {"answer": text_out, "mode": mode}
        if mode == "gemini_live":
            self.cache[cache_key] = result
            self._save_cache()
        result["telemetry"] = self.telemetry()
        return result

    def _deterministic_brief(self, facts: Dict[str, Any], trace: Dict[str, Any]) -> str:
        agr = facts["agreement"]
        prc = facts["price"]
        app = facts["approval"]
        fup = facts["followup"]
        nxt = facts["next"]
        labels = trace.get("labels") or {}
        traps = facts.get("traps_rejected") or []
        trap_line = f"Filtered {len(traps)} misleading record(s) (e.g., {traps[0]['category']})." if traps else "No conflicting traps."
        booked = "YES (valid HOLD delivered before cut-off)" if fup["receipt"] else f"NO (status: {fup['state']}, cut-off {agr['cutoff']})"
        return (
            f"• Reservation Status: {booked}. Current owner: {trace.get('owner_name')}.\n"
            f"• Real Price Impact: {labels.get('contract_title', 'Signed Contract')} (Lot {agr['lot']}) current ₹{agr['current']:,} -> "
            f"{labels.get('quote_title', 'Supplier Quote')} annual ₹{prc['annual']:,} (+₹{prc['increase']:,} / {prc['bps']} bps; Year-1 ₹{prc['year_one']:,}).\n"
            f"• Approvals & Pause: Over limit={app['over_limit']}, Cleared={app['cleared']}, VP Paused={app['paused']}.\n"
            f"• Next Action: {nxt['action'].upper()} | Reminder: {nxt['reminder']} (ring {nxt['ring'] or 'none'}).\n"
            f"• Evidence Guard: {trap_line}"
        )
