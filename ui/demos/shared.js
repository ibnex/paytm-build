// Shared live-data helpers for WorkElate Chief UI Demos 1-4
const ChiefAPI = {
  fmtINR(n) {
    if (n === null || n === undefined) return '—';
    return '₹' + Number(n).toLocaleString('en-IN');
  },
  fmtLakhs(n) {
    if (n === null || n === undefined) return '—';
    return '₹' + (Number(n) / 100000).toFixed(2) + 'L';
  },
  esc(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  },
  shortTime(iso) {
    const m = /T(\d{2}:\d{2})/.exec(iso || '');
    return m ? m[1] : (iso || '');
  },
  pctFromBps(bps) {
    if (bps === null || bps === undefined) return '—';
    return (Number(bps) / 100).toFixed(2) + '%';
  },
  minutesLeft(qAtIso, cutoffIso) {
    if (!qAtIso || !cutoffIso) return null;
    const diff = Math.round((new Date(cutoffIso) - new Date(qAtIso)) / 60000);
    return diff;
  },
  async getCases(size = '1000') {
    const r = await fetch(`/api/cases?size=${size}`);
    return r.json();
  },
  async getDecision(size, qid, unauthorized = false) {
    const r = await fetch(`/api/decision?size=${size}&q=${encodeURIComponent(qid)}&unauthorized=${unauthorized ? 1 : 0}`);
    return r.json();
  },
  async getRecord(size, qid, id, unauthorized = false) {
    const r = await fetch(`/api/record?size=${size}&q=${encodeURIComponent(qid)}&id=${encodeURIComponent(id)}&unauthorized=${unauthorized ? 1 : 0}`);
    return { ok: r.ok, status: r.status, data: await r.json() };
  },
  async replayDuplicate(size, qid) {
    const r = await fetch('/api/replay', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ size, q: qid }),
    });
    return r.json();
  },
  async reviewAction(size, qid, target, decision, text) {
    const r = await fetch('/api/review-action', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ size, q: qid, target, decision, text }),
    });
    return r.json();
  },
  async askChief(size, qid, prompt, unauthorized = false) {
    const r = await fetch('/api/chief-ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ size, q: qid, prompt, unauthorized }),
    });
    return r.json();
  },
  async getBenchmark() {
    const r = await fetch('/api/benchmark');
    return r.ok ? r.json() : null;
  },
  checkSupplierDraftPrivacy(text, result) {
    const tr = (result && result._trace) || {};
    const forbidden = [/\bbps\b/i, /max_bps|year_one_limit|over_limit|sign-?off|exception|cleared/i];
    let leak = forbidden.some(re => re.test(text || ''));
    const flat = (text || '').replace(/,/g, '');
    const nums = [
      result?.price?.annual,
      result?.price?.increase,
      result?.price?.year_one,
      result?.agreement?.current,
      result?.agreement?.original,
    ];
    nums.forEach(n => {
      if (n !== undefined && n !== null && flat.includes(String(n))) leak = true;
    });
    [tr.vp_name, tr.finance_name].forEach(nm => {
      if (nm && (text || '').toLowerCase().includes(nm.toLowerCase())) leak = true;
    });
    return !leak;
  },
  humanSummary(payload) {
    const r = payload?.result;
    const q = payload?.question;
    const tr = r?._trace || {};
    if (!tr.authorized) {
      return {
        authorized: false,
        booked: false,
        verdictTitle: 'Access Denied — No Room Grant',
        verdictSub: tr.reason || 'Fail-closed privacy gate returned null for all 5 groups.',
        actionLabel: 'BLOCKED (NULL)',
        changes: [],
      };
    }
    const a = r.agreement, p = r.price, ap = r.approval, f = r.followup, n = r.next;
    const mins = this.minutesLeft(q.at, a.cutoff);
    const booked = Boolean(f.receipt);
    let verdictTitle, verdictSub, tone;

    if (booked) {
      verdictTitle = 'YES — 12 Buses Are Secured';
      verdictSub = `Valid HOLD delivered (${f.state}) before cut-off. Price remains separate.`;
      tone = 'green';
    } else if (mins !== null && mins <= 0) {
      verdictTitle = 'WINDOW MISSED — Past Cut-off';
      verdictSub = `Supplier booking cut-off (${this.shortTime(a.cutoff)}) passed with no valid HOLD receipt.`;
      tone = 'red';
    } else if (ap.paused) {
      verdictTitle = 'NO — Supplier Contact Paused by VP';
      verdictSub = `Buses not booked yet (${mins} mins left), but ${tr.vp_name} paused external contact.`;
      tone = 'amber';
    } else {
      verdictTitle = 'NO — Buses Are NOT Booked Yet';
      verdictSub = `Owner ${tr.owner_name} is ${f.state} (due ${this.shortTime(f.due)}). ${mins} mins left before ${this.shortTime(a.cutoff)} cut-off!`;
      tone = 'red';
    }

    const actionLabels = {
      request_hold: 'Send Capacity-Only HOLD Draft',
      review_price: 'Review Approved Price & Send HOLD',
      pause_contact: 'Resolve VP Contact Pause Internally',
      escalate: 'Escalate Missed Window Internally',
      closed: 'Complete — Cancel Open Reminders',
    };

    return {
      authorized: true,
      booked,
      tone,
      minsLeft: mins,
      verdictTitle,
      verdictSub,
      actionLabel: actionLabels[n.action] || n.action,
      priceHeadline: `+${this.pctFromBps(p.bps)} recurring (+${this.fmtINR(p.increase)}/yr)`,
      yearOneHeadline: `${this.fmtINR(p.year_one)} incl. one-time mobilisation`,
      approvalHeadline: ap.cleared
        ? 'Both Finance & VP signed off'
        : ap.over_limit
        ? `Exceeds policy limit (${p.bps} bps) — VP exception needed`
        : 'Awaiting Finance & VP sign-offs',
    };
  },
  computeDiff(prevPayload, curPayload) {
    if (!prevPayload || !curPayload) return [];
    const pr = prevPayload.result, cr = curPayload.result;
    if (!pr?._trace?.authorized || !cr?._trace?.authorized) return [];
    if (prevPayload.question.task !== curPayload.question.task) return [];
    const diffs = [];
    if (pr._trace.owner_name !== cr._trace.owner_name) {
      diffs.push(`Owner changed: ${pr._trace.owner_name} → ${cr._trace.owner_name}`);
    }
    if (pr.price.quote !== cr.price.quote) {
      diffs.push(`Quote updated: ${this.pctFromBps(pr.price.bps)} → ${this.pctFromBps(cr.price.bps)}`);
    }
    if (pr.approval.paused !== cr.approval.paused) {
      diffs.push(cr.approval.paused ? 'VP paused supplier contact' : 'VP resumed supplier contact');
    }
    if (pr.approval.cleared !== cr.approval.cleared) {
      diffs.push(cr.approval.cleared ? 'Finance + VP approvals cleared' : 'Approvals reset for new quote');
    }
    if (pr.followup.receipt !== cr.followup.receipt && cr.followup.receipt) {
      diffs.push(`Valid HOLD email delivered (${cr.followup.state})`);
    }
    if (pr.next.action !== cr.next.action || pr.next.reminder !== cr.next.reminder) {
      diffs.push(`Next: ${pr.next.action} → ${cr.next.action} | Reminder: ${cr.next.reminder}`);
    }
    return diffs;
  },
  ensureModal() {
    if (document.getElementById('chiefRecordModal')) return;
    const style = document.createElement('style');
    style.textContent = `
      .cm-backdrop{display:none;position:fixed;inset:0;background:rgba(15,23,42,.55);z-index:9999;align-items:center;justify-content:center;padding:20px;font-family:Inter,-apple-system,sans-serif}
      .cm-backdrop.open{display:flex}
      .cm-card{background:#fff;border-radius:14px;max-width:680px;width:100%;max-height:85vh;overflow-y:auto;padding:20px;box-shadow:0 24px 60px rgba(0,0,0,.25)}
      .cm-hdr{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #e5e7eb;padding-bottom:10px;margin-bottom:12px}
      .cm-pre{font-family:ui-monospace,Menlo,monospace;font-size:12px;white-space:pre-wrap;background:#f8fafc;border:1px solid #e2e8f0;padding:12px;border-radius:8px;color:#0f172a}
      .cm-btn{border:1px solid #d1d5db;background:#fff;padding:6px 12px;border-radius:8px;font-weight:600;cursor:pointer}
    `;
    document.head.appendChild(style);
    const div = document.createElement('div');
    div.id = 'chiefRecordModal';
    div.className = 'cm-backdrop';
    div.onclick = e => { if (e.target === div) div.classList.remove('open'); };
    div.innerHTML = `
      <div class="cm-card">
        <div class="cm-hdr">
          <div><span id="cmTbl" style="font-size:11px;font-weight:700;background:#e0f2fe;color:#0369a1;padding:3px 8px;border-radius:999px">RECORD</span>
          <strong id="cmTitle" style="margin-left:8px;font-size:14px;color:#0f172a">Source Record</strong></div>
          <button class="cm-btn" onclick="document.getElementById('chiefRecordModal').classList.remove('open')">✕ Close</button>
        </div>
        <div id="cmBody"></div>
      </div>`;
    document.body.appendChild(div);
  },
  async openRecord(size, qid, id, unauthorized = false) {
    this.ensureModal();
    const res = await this.getRecord(size, qid, id, unauthorized);
    document.getElementById('cmTbl').textContent = (res.data.table || 'ERROR').toUpperCase();
    document.getElementById('cmTitle').textContent = `Source Record · ${id}`;
    const body = document.getElementById('cmBody');
    if (!res.ok) {
      body.innerHTML = `<div style="background:#fef2f2;color:#991b1b;padding:12px;border-radius:8px;font-size:13px">${this.esc(res.data.error)}</div>`;
    } else {
      const rec = res.data.record || {};
      const txt = rec.text || rec.body || '';
      body.innerHTML =
        (txt ? `<div style="font-size:12px;font-weight:700;color:#0f3d38;margin-bottom:5px">Document / Email Text</div><div class="cm-pre" style="margin-bottom:12px">${this.esc(txt)}</div>` : '') +
        `<div style="font-size:12px;font-weight:700;color:#64748b;margin-bottom:5px">Raw JSON Record</div><div class="cm-pre">${this.esc(JSON.stringify(rec, null, 2))}</div>`;
    }
    document.getElementById('chiefRecordModal').classList.add('open');
  },
};
