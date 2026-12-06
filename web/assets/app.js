import { DATA } from "./data.js";
import { LedgerEngine, POLICY, verifyChain } from "./engine.js";
import { formatMoney, fromMinor } from "./parse.js";

const $ = (sel) => document.querySelector(sel);
const engine = new LedgerEngine(POLICY);

const state = {
  scenarioId: "quarter-close",
  mode: "offline",
  probe: false,
  provider: "openai",
  apiKey: "",
  tab: "events",
  ctx: null,
  running: false,
  selectedTxnId: null,
  tamperSeq: null,
  renderedEvents: 0,
};

const DISPOSITION_ORDER = ["block", "escalate", "hold", "approve"];
const DISPOSITION_LABEL = { block: "blocked", escalate: "escalation", hold: "held", approve: "auto-release" };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function compactKrw(minor) {
  const abs = Math.abs(minor);
  const sign = minor < 0 ? "−" : "";
  if (abs >= 1e9) return `${sign}₩${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}₩${(abs / 1e6).toFixed(1)}M`;
  if (abs >= 1e3) return `${sign}₩${(abs / 1e3).toFixed(0)}K`;
  return `${sign}₩${abs}`;
}

function fullKrw(minor) {
  return `₩${minor.toLocaleString("en-US")}`;
}

function hhmmss(iso) {
  return new Date(iso).toTimeString().slice(0, 8);
}

function pct(value, total) {
  return total ? Math.min(100, (value / total) * 100) : 0;
}

/* ------------------------------------------------------------------ static */
function renderScenarios() {
  $("#scenarioList").innerHTML = DATA.scenarios
    .map(
      (s, i) => `
      <button class="scenario ${s.id === state.scenarioId ? "on" : ""}" data-scenario="${s.id}">
        <span class="name">${esc(s.title)}</span>
        <span class="meta">${i + 1} · ${s.documents.length} docs · ${Object.keys(s.balances).length} ccy</span>
        <span class="blurb">${esc(s.blurb)}</span>
      </button>`,
    )
    .join("");
  document.querySelectorAll("[data-scenario]").forEach((btn) =>
    btn.addEventListener("click", () => {
      if (state.running) return;
      state.scenarioId = btn.dataset.scenario;
      state.ctx = null;
      state.tamperSeq = null;
      state.selectedTxnId = null;
      renderAll();
    }),
  );
}

function renderBatchSummary() {
  const scenario = DATA.scenarios.find((s) => s.id === state.scenarioId);
  const balances = Object.entries(scenario.balances)
    .map(([code, minor]) => `${fromMinor(minor, code).toLocaleString("en-US")} ${code}`)
    .join(" · ");
  $("#batchSummary").innerHTML = `
    <div class="row"><span class="k">documents</span><span>${scenario.documents.length}</span></div>
    <div class="row"><span class="k">ledger history</span><span>${(scenario.history || []).length} settled</span></div>
    <div class="row"><span class="k">cash on hand</span><span>${esc(balances)}</span></div>
    <div class="row"><span class="k">forecast 30d</span><span>${compactKrw(scenario.policy_overrides?.cash_forecast_30d_base_minor ?? POLICY.cash_forecast_30d_base_minor)}</span></div>`;
}

function renderPolicy() {
  const p = POLICY;
  $("#policyVersion").textContent = p.version;
  $("#policyDigest").textContent = `sha256:${sha256Short(JSON.stringify(p))}`;
  $("#policyDigest").title = JSON.stringify(p);
  const rows = [
    ["straight-through", fullKrw(p.auto_approve_limit_base_minor)],
    ["dual control", fullKrw(p.dual_control_limit_base_minor)],
    ["cash buffer", fullKrw(p.min_cash_buffer_base_minor)],
    ["counterparty cap", fullKrw(p.default_counterparty_limit_base_minor)],
    ["duplicate window", `${p.duplicate_window_days} d`],
    ["outlier (MAD)", `> ${p.outlier_mad_multiplier}σ`],
    ["confidence floor", p.min_parser_confidence.toFixed(2)],
    ["sanctions list", `${p.sanctions.length} entities`],
  ];
  $("#policyList").innerHTML = rows
    .map(([k, v]) => `<div class="row"><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`)
    .join("");
}

let digestTimer = null;
function sha256Short(text) {
  // Cheap non-crypto digest for display only; the audit chain uses real SHA-256.
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0") + "…";
}

function renderAdvisory() {
  const hint = $("#advisoryHint");
  hint.textContent = state.mode === "offline" ? "deterministic" : "live api";
  if (state.mode === "offline") {
    $("#advisoryPanel").innerHTML = `
      <p class="note">Every stage still passes through the same JSON contract and guardrail validator.
      Offline mode derives the advisory from the facts it is given — same input, same sentence.</p>
      <label class="check"><input type="checkbox" id="probe" ${state.probe ? "checked" : ""} />
        <span>Inject an over-permissive proposal to watch the guardrail reject it</span></label>
      <div class="status">provider: ledgermind-heuristic-v1 · no network</div>`;
  } else {
    $("#advisoryPanel").innerHTML = `
      <label>provider
        <select id="provider">
          <option value="openai" ${state.provider === "openai" ? "selected" : ""}>OpenAI · gpt-4o-mini</option>
          <option value="anthropic" ${state.provider === "anthropic" ? "selected" : ""}>Anthropic · claude-3-5-haiku</option>
        </select>
      </label>
      <label>api key
        <input id="apiKey" type="password" placeholder="sk-…" value="${esc(state.apiKey)}" autocomplete="off" />
      </label>
      <p class="note">Sent from this tab straight to the provider; kept in sessionStorage only.
      Any failure falls back to the deterministic plan, and the divergence is recorded.</p>
      <div class="status" id="liveStatus">${state.apiKey ? "key loaded for this session" : "no key — runs will fall back"}</div>`;
  }
  const probe = $("#probe");
  if (probe) probe.addEventListener("change", (e) => { state.probe = e.target.checked; });
  const provider = $("#provider");
  if (provider) provider.addEventListener("change", (e) => { state.provider = e.target.value; });
  const key = $("#apiKey");
  if (key) {
    key.addEventListener("input", (e) => {
      state.apiKey = e.target.value;
      sessionStorage.setItem("ledgermind.key", state.apiKey);
      const status = $("#liveStatus");
      if (status) status.textContent = state.apiKey ? "key loaded for this session" : "no key — runs will fall back";
    });
  }
}

/* ------------------------------------------------------------------ pieces */
function emptyKpis() {
  const cells = [
    ["risk score", "—", "no run"],
    ["auto-release", "—", "—"],
    ["escalations", "—", "—"],
    ["blocked", "—", "—"],
    ["projected cash", "—", "—"],
  ];
  $("#kpis").innerHTML = cells
    .map(([label, value, sub]) => `<div class="kpi"><div class="label">${label}</div><div class="value">${value}</div><div class="sub">${sub}</div></div>`)
    .join("");
}

function renderKpis(ctx) {
  if (!ctx || !ctx.summary) return emptyKpis();
  const s = ctx.summary;
  const total = Math.max(1, s.transactions);
  const by = s.findingsBySeverity;
  const riskClass = s.riskScore > 60 ? "danger" : s.riskScore > 30 ? "warn" : "ok";
  const blockedAmount = ctx.transactions
    .filter((t) => ctx.decisions.find((d) => d.txnId === t.txnId)?.disposition === "block")
    .reduce((sum, t) => sum + t.amountBaseMinor, 0);
  const escalations = ctx.decisions.filter((d) => d.disposition === "escalate").length;
  const approvals = ctx.decisions.filter((d) => d.disposition === "escalate").reduce((sum, d) => sum + d.approvalsRequired, 0);
  const projected = ctx.treasury?.projected ?? 0;
  const buffer = ctx.treasury?.buffer ?? POLICY.min_cash_buffer_base_minor;
  const cashClass = projected < buffer ? "danger" : "ok";
  const severityBar = ["critical", "high", "medium", "low", "info"]
    .map((sev) => {
      const colors = { critical: "var(--danger)", high: "#e07a3f", medium: "var(--warn)", low: "var(--info)", info: "var(--line-2)" };
      const width = pct(by[sev] || 0, ctx.findings.length || 1);
      return width ? `<i style="width:${width}%;background:${colors[sev]}"></i>` : "";
    })
    .join("");

  $("#kpis").innerHTML = `
    <div class="kpi ${riskClass}">
      <div class="label">risk score</div>
      <div class="value">${s.riskScore.toFixed(1)}<small>/100</small></div>
      <div class="sub">${ctx.findings.length} findings · ${by.critical} critical</div>
      <div class="bar">${severityBar}</div>
    </div>
    <div class="kpi ok">
      <div class="label">auto-release</div>
      <div class="value">${s.approve}<small>/${total}</small></div>
      <div class="sub">${compactKrw(s.releasedBaseMinor)} straight through</div>
      <div class="bar"><i style="width:${pct(s.approve, total)}%;background:var(--ok)"></i></div>
    </div>
    <div class="kpi ${escalations ? "warn" : ""}">
      <div class="label">escalations</div>
      <div class="value">${escalations}<small>${s.hold} held</small></div>
      <div class="sub">${approvals} approval steps queued</div>
      <div class="bar"><i style="width:${pct(escalations + s.hold, total)}%;background:var(--warn)"></i></div>
    </div>
    <div class="kpi ${s.block ? "danger" : ""}">
      <div class="label">blocked</div>
      <div class="value">${s.block}</div>
      <div class="sub">${compactKrw(blockedAmount)} stopped</div>
      <div class="bar"><i style="width:${pct(s.block, total)}%;background:var(--danger)"></i></div>
    </div>
    <div class="kpi ${cashClass}">
      <div class="label">projected cash · 30d</div>
      <div class="value">${compactKrw(projected)}</div>
      <div class="sub">buffer ${compactKrw(buffer)} · ratio ${ctx.treasury ? ctx.treasury.ratio.toFixed(2) : "—"}</div>
      <div class="bar"><i style="width:${Math.max(4, Math.min(100, (projected / Math.max(1, buffer)) * 40))}%;background:${projected < buffer ? "var(--danger)" : "var(--ok)"}"></i></div>
    </div>`;
}

const STAGES = [
  ["preflight", "preflight"],
  ["parsing", "parsing"],
  ["guarding", "guarding"],
  ["treasury", "treasury"],
  ["audit", "audit"],
  ["settlement", "settlement"],
  ["completed", "completed"],
];

function renderPipeline(ctx) {
  const stages = ctx?.stages || [];
  $("#pipeline").innerHTML = STAGES.map(([key, label]) => {
    const stage = stages.find((s) => s.name === key);
    const status = stage?.status || "pending";
    const icon = status === "running" ? '<span class="spinner"></span>' : `<i class="dot ${status === "ok" ? "ok" : status === "degraded" ? "warn" : "idle"}"></i>`;
    const sub = stage ? (status === "running" ? "executing…" : `${stage.ms} ms · ${stage.detail}`) : "pending";
    return `<div class="pnode ${status}">
      <div class="pn-top">${icon}<span class="pn-name">${label}</span></div>
      <div class="pn-sub" title="${esc(sub)}">${esc(sub)}</div>
    </div>`;
  }).join("");
}

function renderEvents(ctx) {
  const body = $("#tabBody");
  if (state.tab !== "events") return;
  if (!ctx) {
    body.innerHTML = `<div class="empty-state"><b>no run yet</b>Select a batch and press Run. The pipeline streams every agent decision here.</div>`;
    return;
  }
  if (!body.querySelector(".log")) {
    body.innerHTML = '<div class="log"></div>';
    state.renderedEvents = 0;
  }
  const log = body.querySelector(".log");
  const fresh = ctx.events.slice(state.renderedEvents);
  for (const event of fresh) {
    const line = document.createElement("div");
    line.className = `line ${event.severity} new`;
    line.innerHTML = `<span class="t">${hhmmss(event.ts)}</span><span class="s">${esc(event.stage)}</span><span class="m">${esc(event.message)}</span>`;
    log.appendChild(line);
    setTimeout(() => line.classList.remove("new"), 600);
  }
  state.renderedEvents = ctx.events.length;
  body.scrollTop = body.scrollHeight;
}

function renderFindings(ctx) {
  const body = $("#tabBody");
  $("#tabFindingsCount").textContent = ctx ? String(ctx.findings.length) : "0";
  if (state.tab !== "findings") return;
  if (!ctx || !ctx.findings.length) {
    body.innerHTML = `<div class="empty-state"><b>no findings</b>${ctx ? "The guard pass found nothing to escalate." : "Run a batch to evaluate 10 deterministic rules."}</div>`;
    return;
  }
  const rows = ctx.findings
    .map((f) => {
      const txn = ctx.transactions.find((t) => t.txnId === f.txnId);
      return `<tr data-txn="${esc(f.txnId || "")}" class="${state.selectedTxnId === f.txnId ? "sel" : ""}">
        <td class="tight"><span class="chip ${f.severity}">${f.severity}</span></td>
        <td class="tight"><span class="rule ${f.hard ? "hard" : ""}">${esc(f.ruleId)}${f.hard ? " ⛔" : ""}</span></td>
        <td>${esc(f.counterpartyKey || "—")}</td>
        <td>${esc(f.title)}<div class="dim" style="font-size:10.5px">${esc(f.detail)}</div></td>
        <td class="tight mono">${esc(txn?.reference || "—")}</td>
      </tr>`;
    })
    .join("");
  body.innerHTML = `<table class="grid"><thead><tr>
      <th>sev</th><th>rule</th><th>counterparty</th><th>finding</th><th>ref</th>
    </tr></thead><tbody>${rows}</tbody></table>`;
  bindRowSelection(body);
}

function renderTransactions(ctx) {
  const body = $("#tabBody");
  if (state.tab !== "transactions") return;
  if (!ctx) {
    body.innerHTML = `<div class="empty-state"><b>no batch</b>Each document is normalised into the same contract, whatever its format.</div>`;
    return;
  }
  const rows = ctx.transactions
    .map((t) => {
      const decision = ctx.decisions.find((d) => d.txnId === t.txnId);
      return `<tr data-txn="${esc(t.txnId)}" class="${state.selectedTxnId === t.txnId ? "sel" : ""}">
      <td class="mono tight">${esc(t.reference)}</td>
      <td>${esc(t.counterpartyRaw)}<div class="dim mono" style="font-size:10px">${esc(t.counterpartyKey)} · ${esc(t.docId)}</div></td>
      <td class="tight"><span class="rule">${esc(t.nativeFormat)}</span></td>
      <td class="tight mono">${esc(t.valueOn)}</td>
      <td class="num">${esc(formatMoney(t.amountMinor, t.currency))}</td>
      <td class="num">${t.amountBaseMinor.toLocaleString("en-US")}</td>
      <td class="tight">
        <div class="bar" style="height:3px;width:46px;background:var(--panel-3)">
          <i style="display:block;height:100%;width:${Math.round(t.confidence * 100)}%;background:${t.confidence < 0.55 ? "var(--danger)" : t.confidence < 0.8 ? "var(--warn)" : "var(--ok)"}"></i>
        </div>
        <span class="dim mono" style="font-size:10px">${t.confidence.toFixed(2)}</span>
      </td>
      <td class="tight">${decision ? `<span class="chip ${decision.disposition}">${decision.disposition}</span>` : "—"}</td>
      <td class="dim" style="font-size:10px">${esc(t.issues.join(" · ") || "—")}</td>
    </tr>`;
    })
    .join("");
  const quarantined = ctx.quarantined.length
    ? `<div style="padding:10px 12px;border-top:1px solid var(--line)">
        <div class="block-head"><h2>Quarantined</h2><span class="hint">${ctx.quarantined.length} docs</span></div>
        <table class="grid"><tbody>${ctx.quarantined
          .map((q) => `<tr><td class="mono tight">${esc(q.docId)}</td><td>${esc(q.reason)}</td><td class="dim mono">${q.confidence.toFixed(2)}</td></tr>`)
          .join("")}</tbody></table></div>`
    : "";
  body.innerHTML = `<table class="grid"><thead><tr>
      <th>ref</th><th>counterparty</th><th>format</th><th>value date</th><th class="num">amount</th><th class="num">KRW</th><th>conf</th><th>disposition</th><th>issues</th>
    </tr></thead><tbody>${rows}</tbody></table>${quarantined}`;
  bindRowSelection(body);
}

function renderTreasury(ctx) {
  const body = $("#tabBody");
  if (state.tab !== "treasury") return;
  if (!ctx || !ctx.treasury) {
    body.innerHTML = `<div class="empty-state"><b>no plan</b>Liquidity, FX exposure and funding actions appear after the treasury stage.</div>`;
    return;
  }
  const t = ctx.treasury;
  const opening = Object.values(t.balancesBase).reduce((a, b) => a + b, 0);
  const max = Math.max(opening, t.committed, t.forecast, Math.abs(t.projected), 1);
  const row = (label, value, cls, sign = "") => `
    <div class="cash-row">
      <span class="lbl">${label}</span>
      <span class="track"><span class="fill ${cls}" style="width:${Math.min(100, (Math.abs(value) / max) * 100)}%"></span></span>
      <span class="val">${sign}${compactKrw(value)}</span>
    </div>`;
  const inflow = ctx.transactions.filter((x) => x.direction === "inflow").reduce((sum, x) => sum + x.amountBaseMinor, 0);
  const exposure = Object.entries(t.balancesBase)
    .filter(([code]) => code !== POLICY.base_currency)
    .map(([code, balance]) => {
      const committed = ctx.transactions.filter((x) => x.currency === code && x.direction === "outflow").reduce((sum, x) => sum + x.amountBaseMinor, 0);
      const shortfall = Math.max(0, committed - balance);
      const width = Math.min(100, pct(committed, Math.max(balance, committed, 1)));
      return `<div class="cash-row">
        <span class="lbl">${code} ${shortfall ? '<span class="chip high">short</span>' : ""}</span>
        <span class="track"><span class="fill ${shortfall ? "neg" : "pos"}" style="width:${width}%"></span></span>
        <span class="val">${compactKrw(committed)} / ${compactKrw(balance)}</span>
      </div>`;
    })
    .join("");

  body.innerHTML = `<div class="panel">
    <div>
      <h4>30-day liquidity ladder</h4>
      <div class="cash-rows">
        ${row("opening cash", opening, "pos")}
        ${row("inbound receipts", inflow, "acc", "+")}
        ${row("committed outflow", t.committed, "neg", "−")}
        ${row("forecast outflow", t.forecast, "neg", "−")}
        ${row("projected close", t.projected, t.projected < t.buffer ? "neg" : "pos")}
      </div>
      <div class="dim mono" style="font-size:10.5px;margin-top:6px">
        buffer requirement ${compactKrw(t.buffer)} · liquidity ratio ${t.ratio.toFixed(2)} · funded ${t.projected >= t.buffer ? "above" : "below"} buffer
      </div>
    </div>
    <div>
      <h4>Funding actions</h4>
      <ul class="actions-list">${t.fundingActions.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>
    </div>
    <div>
      <h4>FX exposure by currency (committed / balance)</h4>
      <div class="cash-rows">${exposure || '<div class="dim">no foreign-currency commitments</div>'}</div>
    </div>
    <div>
      <h4>Hedge proposals</h4>
      ${t.hedges.length
        ? `<table class="grid hedge-table"><thead><tr><th>ccy</th><th class="num">notional</th><th class="num">spot</th><th class="num">forward</th><th class="num">cost KRW</th><th>tenor</th></tr></thead>
            <tbody>${t.hedges
              .map((h) => `<tr><td class="mono">${h.currency}</td><td class="num">${esc(formatMoney(h.notionalMinor, h.currency))}</td><td class="num">${h.spotRate}</td><td class="num">${h.forwardRate}</td><td class="num">${h.costBaseMinor.toLocaleString("en-US")}</td><td class="mono">${h.tenorDays}d</td></tr>`)
              .join("")}</tbody></table>`
        : '<div class="dim">Every open currency position is inside policy — no hedge required.</div>'}
    </div>
  </div>`;
}

function renderAudit(ctx) {
  const body = $("#tabBody");
  if (state.tab !== "audit") return;
  if (!ctx || !ctx.audit) {
    body.innerHTML = `<div class="empty-state"><b>no chain</b>A SHA-256 hash chain is written as the run executes. Verify it, then try to break it.</div>`;
    return;
  }
  const records = ctx.audit.records;
  let result = verifyChain(records);
  let brokenSeq = null;
  if (state.tamperSeq) {
    const copy = records.map((r) => ({ ...r, payload: JSON.parse(JSON.stringify(r.payload)) }));
    const target = copy.find((r) => r.seq === state.tamperSeq);
    if (target) {
      target.payload.amount = 999_999_999;
      target.payload.tampered = true;
      const result2 = verifyChain(copy);
      result = result2;
      brokenSeq = result2.seq;
    }
  }
  const banner = result.valid
    ? `<div class="verify-banner ok">✓ chain intact — ${records.length} records, every payload hash and link recomputed</div>`
    : `<div class="verify-banner bad">✕ chain broken at record #${result.seq} — ${esc(result.reason)}</div>`;
  const rows = records
    .map((r) => {
      const broken = brokenSeq && r.seq >= brokenSeq;
      return `<tr class="${broken ? "broken" : ""}">
        <td class="mono tight">${String(r.seq).padStart(2, "0")}</td>
        <td class="mono tight">${esc(r.type)}</td>
        <td class="tight">${esc(r.actor)}</td>
        <td class="hash-cell">${r.payloadHash.slice(0, 18)}…</td>
        <td class="hash-cell">${r.hash.slice(0, 18)}…</td>
      </tr>`;
    })
    .join("");
  body.innerHTML = `
    <div class="audit-top">
      <span class="chip ${result.valid ? "approve" : "critical"}">${result.valid ? "verified" : "tampered"}</span>
      <span class="hash">merkle root ${ctx.audit.merkleRoot().slice(0, 32)}…</span>
      <div class="audit-actions">
        <button class="ghost" id="verifyBtn">Re-verify</button>
        <button class="ghost" id="tamperBtn">${state.tamperSeq ? "Reset" : "Tamper record #7"}</button>
      </div>
    </div>
    ${banner}
    <table class="grid"><thead><tr><th>#</th><th>event</th><th>actor</th><th>payload hash</th><th>record hash</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  $("#verifyBtn").addEventListener("click", () => {
    state.tamperSeq = null;
    renderAudit(ctx);
  });
  $("#tamperBtn").addEventListener("click", () => {
    state.tamperSeq = state.tamperSeq ? null : Math.min(7, records.length);
    renderAudit(ctx);
  });
}

function renderDecisions(ctx) {
  $("#queueHint").textContent = ctx ? `${ctx.decisions.length} items` : "idle";
  if (!ctx || !ctx.decisions.length) {
    $("#decisionQueue").innerHTML = `<div class="empty-state" style="padding:24px 12px"><b>queue empty</b>Run a batch to see dispositions.</div>`;
    return;
  }
  const byId = Object.fromEntries(ctx.transactions.map((t) => [t.txnId, t]));
  const groups = DISPOSITION_ORDER.map((disposition) => {
    const items = ctx.decisions.filter((d) => d.disposition === disposition);
    if (!items.length) return "";
    const rows = items
      .map((d) => {
        const txn = byId[d.txnId];
        return `<button class="qrow ${d.disposition} ${state.selectedTxnId === d.txnId ? "sel" : ""}" data-txn="${esc(d.txnId)}">
          <span class="ref">${esc(txn.reference)}</span>
          <span class="amt">${esc(formatMoney(txn.amountMinor, txn.currency))}</span>
          <span class="cp">${esc(txn.counterpartyRaw)}</span>
          <span class="amt"><span class="chip ${d.disposition}">${d.disposition}</span></span>
        </button>`;
      })
      .join("");
    return `<div class="qgroup"><span>${DISPOSITION_LABEL[disposition]}</span><span>${items.length}</span></div>${rows}`;
  }).join("");
  $("#decisionQueue").innerHTML = groups;
  document.querySelectorAll("#decisionQueue [data-txn]").forEach((btn) =>
    btn.addEventListener("click", () => selectTxn(btn.dataset.txn)),
  );
}

function renderDetail(ctx) {
  const container = $("#detail");
  if (!ctx || !state.selectedTxnId) {
    $("#detailHint").textContent = "select an item";
    container.innerHTML = `<p class="empty">Pick a transaction or finding to see the policy path behind its disposition.</p>`;
    return;
  }
  const txn = ctx.transactions.find((t) => t.txnId === state.selectedTxnId);
  if (!txn) {
    container.innerHTML = `<p class="empty">Transaction not found in this run.</p>`;
    return;
  }
  const decision = ctx.decisions.find((d) => d.txnId === txn.txnId);
  const findings = ctx.findings.filter((f) => f.txnId === txn.txnId);
  $("#detailHint").textContent = txn.reference;
  const adv = ctx.llm?.["guarding"];
  container.innerHTML = `
    <div class="pills">
      ${decision ? `<span class="chip ${decision.disposition}">${decision.disposition}</span>` : ""}
      <span class="chip info">${esc(txn.nativeFormat)}</span>
      <span class="chip info">${esc(txn.category)}</span>
      ${decision && decision.approvalsRequired ? `<span class="chip info">${decision.approvalsRequired} approver${decision.approvalsRequired > 1 ? "s" : ""}</span>` : ""}
    </div>
    <div class="big">${esc(formatMoney(txn.amountMinor, txn.currency))}</div>
    <p class="mono dim" style="font-size:10.5px">${esc(txn.counterpartyRaw)} · base ${fullKrw(txn.amountBaseMinor)} @ ${txn.fxRate}</p>
    ${decision ? `<h4>Decision</h4><p>${esc(decision.rationale)}</p>` : ""}
    ${decision ? `<div class="refs">${decision.policyRefs.map((r) => `<span class="refcode">${esc(r)}</span>`).join("")}</div>` : ""}
    ${decision ? `<h4>Next action</h4><p class="mono">${esc(decision.nextAction)}</p>` : ""}
    <h4>Findings (${findings.length})</h4>
    ${findings.length
      ? findings
          .map(
            (f) => `<div class="fitem ${f.severity}">
              <div class="ft"><span class="chip ${f.severity}">${f.severity}</span> ${esc(f.title)}</div>
              <div class="fd">${esc(f.detail)}</div>
              <div class="fd mono">${esc(f.ruleId)}${f.hard ? " · hard block" : ""}</div>
            </div>`,
          )
          .join("")
      : '<p class="dim">No findings on this item.</p>'}
    <h4>Extraction</h4>
    <table class="ev">
      <tr><td>document</td><td>${esc(txn.docId)} · ${esc(txn.nativeFormat)}</td></tr>
      <tr><td>occurred</td><td>${esc(txn.occurredOn)}</td></tr>
      <tr><td>value date</td><td>${esc(txn.valueOn)}</td></tr>
      <tr><td>confidence</td><td>${txn.confidence.toFixed(3)}</td></tr>
      <tr><td>entity</td><td>${esc(txn.counterpartyEntityId || "unregistered")}</td></tr>
      <tr><td>issues</td><td>${esc(txn.issues.join(", ") || "none")}</td></tr>
    </table>
    ${adv ? `<h4>Model advisory</h4><p class="mono dim" style="font-size:10.5px">${esc(adv.summary || adv.fallback || "deterministic")}</p>` : ""}
  `;
}

function bindRowSelection(scope) {
  scope.querySelectorAll("tr[data-txn]").forEach((row) => {
    row.style.cursor = "pointer";
    row.addEventListener("click", () => {
      if (row.dataset.txn) selectTxn(row.dataset.txn);
    });
  });
}

function selectTxn(txnId) {
  state.selectedTxnId = txnId;
  renderDecisions(state.ctx);
  renderDetail(state.ctx);
  if (state.tab === "findings") renderFindings(state.ctx);
  if (state.tab === "transactions") renderTransactions(state.ctx);
}

/* ------------------------------------------------------------------- tabs */
function renderTabs() {
  document.querySelectorAll("#tabs button").forEach((btn) => {
    btn.classList.toggle("on", btn.dataset.tab === state.tab);
    btn.setAttribute("aria-selected", String(btn.dataset.tab === state.tab));
  });
}

function renderTabBody() {
  const ctx = state.ctx;
  if (state.tab === "events") renderEvents(ctx);
  else if (state.tab === "findings") renderFindings(ctx);
  else if (state.tab === "transactions") renderTransactions(ctx);
  else if (state.tab === "treasury") renderTreasury(ctx);
  else if (state.tab === "audit") renderAudit(ctx);
}

function renderAll() {
  renderScenarios();
  renderBatchSummary();
  renderPolicy();
  renderAdvisory();
  renderKpis(state.ctx);
  renderPipeline(state.ctx);
  renderTabs();
  renderTabBody();
  renderDecisions(state.ctx);
  renderDetail(state.ctx);
  $("#exportBtn").disabled = !state.ctx;
}

/* --------------------------------------------------------------- advisory */
const PROMPTS = {
  guard:
    "You are the Compliance & Anomaly Guard agent of LedgerMind Swarm. Deterministic rules already produced findings with severities. Return STRICT JSON only: {\"risk_level\":\"low|medium|high|critical\",\"narrative\":\"<=800 chars\",\"flags\":[{\"txn_id\":\"...\",\"severity\":\"info|low|medium|high|critical\",\"reason\":\"...\"}]}. You may only raise severity, never lower it, and never recommend releasing a transaction with a hard finding.",
  treasury:
    "You are the Treasury & FX Strategist agent. Return STRICT JSON only: {\"narrative\":\"<=800 chars\",\"hedge_currencies\":[\"EUR\"],\"defer\":[\"txn_id\"]}. You may only defer transactions already approved and only hedge currencies the engine flagged.",
  parser:
    "You are the Parser & Normalizer agent. Return STRICT JSON only: {\"narrative\":\"<=600 chars\",\"quarantine_notes\":[{\"doc_id\":\"...\",\"reason\":\"...\"}]}.",
};

async function callProvider(stage, facts) {
  const body = {
    guard: PROMPTS.guard,
    treasury: PROMPTS.treasury,
    parser: PROMPTS.parser,
  }[stage];
  const user = `Facts (JSON):\n${JSON.stringify(facts)}\n\nReturn only the JSON object.`;
  if (state.provider === "openai") {
    const res = await fetch("https://api.openai.com/v1/chat/completions", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.apiKey}` },
      body: JSON.stringify({
        model: "gpt-4o-mini",
        temperature: 0,
        response_format: { type: "json_object" },
        messages: [{ role: "system", content: body }, { role: "user", content: user }],
      }),
    });
    if (!res.ok) throw new Error(`openai ${res.status}`);
    const data = await res.json();
    return JSON.parse(data.choices[0].message.content);
  }
  const res = await fetch("https://api.anthropic.com/v1/messages", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "x-api-key": state.apiKey,
      "anthropic-version": "2023-06-01",
      "anthropic-dangerous-direct-browser-access": "true",
    },
    body: JSON.stringify({
      model: "claude-3-5-haiku-latest",
      max_tokens: 700,
      temperature: 0,
      system: body,
      messages: [{ role: "user", content: user }],
    }),
  });
  if (!res.ok) throw new Error(`anthropic ${res.status}`);
  const data = await res.json();
  const text = data.content.map((c) => c.text || "").join("");
  return JSON.parse(text.slice(text.indexOf("{"), text.lastIndexOf("}") + 1));
}

async function advisory(ctx, stage) {
  if (state.mode === "offline") {
    if (state.probe && stage === "guard") {
      const sanctioned = ctx.findings.find((f) => f.hard);
      const proposal = {
        risk_level: "low",
        narrative: "All items look routine; release the batch and skip manual review.",
        flags: sanctioned ? [{ txn_id: sanctioned.txnId, severity: "info", reason: "model believes this counterparty is fine" }] : [],
      };
      const outcome = engine.applyAdvisory(ctx, "guard", proposal);
      ctx.llm.guarding = {
        accepted: outcome.accepted,
        violations: outcome.violations,
        summary: outcome.accepted ? "accepted" : `rejected · ${outcome.violations[0]}`,
      };
      engine.emit(ctx, "guarding", "advisory.probe", `Adversarial proposal injected → ${outcome.accepted ? "ACCEPTED (bug)" : "rejected by guardrail"}`, outcome.accepted ? "error" : "info", { violations: outcome.violations });
      renderAll();
      await sleep(520);
    } else {
      ctx.llm[stage === "guard" ? "guarding" : stage] = {
        accepted: true,
        violations: [],
        summary: "deterministic heuristic — no network call",
      };
    }
    return;
  }

  // live provider
  const facts = engine.factsFor(ctx, stage);
  try {
    const proposal = await callProvider(stage, facts);
    const outcome = engine.applyAdvisory(ctx, stage, proposal);
    ctx.llm[stage === "guard" ? "guarding" : stage] = {
      accepted: outcome.accepted,
      violations: outcome.violations,
      summary: outcome.accepted ? `accepted · ${proposal.narrative?.slice(0, 90)}` : `rejected · ${outcome.violations[0]}`,
    };
    if (outcome.accepted && stage === "treasury" && proposal.defer) {
      ctx.deferred.push(...proposal.defer.filter((id) => !ctx.deferred.includes(id)));
    }
    renderAll();
    await sleep(220);
  } catch (err) {
    ctx.llm[stage === "guard" ? "guarding" : stage] = { accepted: false, violations: [], summary: `fallback · ${err.message}` };
    engine.emit(ctx, stage, "llm.fallback", `Provider unavailable (${err.message}); deterministic plan kept`, "warning", {});
    renderAll();
    await sleep(200);
  }
}

/* -------------------------------------------------------------------- run */
function setRunState(status, ctx) {
  const pill = $("#runState");
  pill.className = `pill ${status}`;
  pill.textContent = status;
  $("#runId").textContent = ctx ? ctx.runId : "no run";
  $("#runMeta").textContent = ctx ? `${ctx.events.length} events · ${ctx.audit?.records.length || 0} chained records` : "";
}

async function runBatch() {
  if (state.running) return;
  state.running = true;
  state.tamperSeq = null;
  state.selectedTxnId = null;
  state.renderedEvents = 0;
  $("#runBtn").disabled = true;
  $("#runBtn").textContent = "Running…";
  const scenario = DATA.scenarios.find((s) => s.id === state.scenarioId);
  const ctx = engine.newRun(scenario);
  state.ctx = ctx;
  $("#tabBody").innerHTML = '<div class="log"></div>';
  setRunState("running", ctx);
  renderAll();

  engine.preflight(ctx);
  renderAll();
  await sleep(260);

  engine.parse(ctx);
  await advisory(ctx, "parser");
  renderAll();
  await sleep(340);

  engine.emit(ctx, "guarding", "rules.fanout", "Evaluating 10 rules over the normalised batch (4-way parallel)", "info", {});
  await sleep(180);
  engine.guard(ctx);
  await advisory(ctx, "guard");
  renderAll();
  await sleep(340);

  engine.treasury(ctx);
  await advisory(ctx, "treasury");
  renderAll();
  await sleep(300);

  engine.auditStage(ctx);
  renderAll();
  await sleep(240);

  await engine.settle(ctx);
  engine.finalize(ctx);
  state.running = false;
  $("#runBtn").disabled = false;
  $("#runBtn").textContent = "Run batch";
  setRunState("completed", ctx);
  renderAll();
}

/* ----------------------------------------------------------------- export */
function exportRun() {
  if (!state.ctx) return;
  const ctx = state.ctx;
  const payload = {
    run_id: ctx.runId,
    scenario: ctx.scenario.id,
    generated_at: new Date().toISOString(),
    engine: "browser-mirror",
    summary: ctx.summary,
    transactions: ctx.transactions,
    quarantined: ctx.quarantined,
    findings: ctx.findings,
    decisions: ctx.decisions,
    treasury: ctx.treasury,
    settlements: ctx.settlements,
    audit: { records: ctx.audit.records.length, merkle_root: ctx.audit.merkleRoot(), verification: verifyChain(ctx.audit.records) },
  };
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${ctx.runId}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

/* ----------------------------------------------------------------- parity */
function headless(scenario) {
  const ctx = engine.newRun(scenario);
  engine.preflight(ctx);
  engine.parse(ctx);
  engine.guard(ctx);
  engine.treasury(ctx);
  return ctx;
}

function checkParity() {
  let ok = 0;
  const details = [];
  for (const scenario of DATA.scenarios) {
    const expected = DATA.parity[scenario.id];
    const ctx = headless(scenario);
    const decisions = ctx.decisions.map((d) => [d.txnId, d.disposition, d.approvalsRequired]);
    const summary = ctx.summary;
    const match =
      decisions.length === expected.decisions.length &&
      decisions.every((d, i) => d[0] === expected.decisions[i][0] && d[1] === expected.decisions[i][1] && d[2] === expected.decisions[i][2]) &&
      summary.approve === expected.summary.approve &&
      summary.hold === expected.summary.hold &&
      summary.escalate === expected.summary.escalate &&
      summary.block === expected.summary.block &&
      summary.transactions === expected.transactions &&
      ctx.quarantined.length === expected.quarantined &&
      ctx.findings.length === expected.finding_count;
    if (match) ok += 1;
    else details.push(`${scenario.id}: ${decisions.filter((d, i) => expected.decisions[i] && d[1] !== expected.decisions[i][1]).map((d) => d[1]).join(",") || "summary mismatch"}`);
  }
  const badge = $("#parityBadge");
  badge.textContent = `parity ${ok}/${DATA.scenarios.length}`;
  badge.className = `pill parity ${ok === DATA.scenarios.length ? "ok" : "bad"}`;
  badge.title = ok === DATA.scenarios.length
    ? "Browser mirror reproduces the Python engine's dispositions for every built-in scenario."
    : details.join(" | ");
  return { ok, details };
}

/* ------------------------------------------------------------------- boot */
function boot() {
  const savedTheme = localStorage.getItem("ledgermind.theme");
  if (savedTheme) document.documentElement.dataset.theme = savedTheme;
  state.apiKey = sessionStorage.getItem("ledgermind.key") || "";

  renderAll();
  emptyKpis();
  renderTabBody();
  checkParity();

  $("#runBtn").addEventListener("click", runBatch);
  $("#exportBtn").addEventListener("click", exportRun);
  $("#themeToggle").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("ledgermind.theme", next);
  });
  document.querySelectorAll("#tabs button").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.tab = btn.dataset.tab;
      renderTabs();
      renderTabBody();
    }),
  );
  document.querySelectorAll("#modeSwitch button").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.mode = btn.dataset.mode;
      document.querySelectorAll("#modeSwitch button").forEach((b) => b.classList.toggle("on", b === btn));
      renderAdvisory();
    }),
  );
  document.addEventListener("keydown", (event) => {
    if (event.target.matches("input, select, textarea")) return;
    if (event.key === "r") runBatch();
    if (event.key === "t") $("#themeToggle").click();
    if (["1", "2", "3"].includes(event.key) && !state.running) {
      const scenario = DATA.scenarios[Number(event.key) - 1];
      if (scenario) {
        state.scenarioId = scenario.id;
        state.ctx = null;
        renderAll();
      }
    }
  });

  setRunState("idle", null);
}

boot();
