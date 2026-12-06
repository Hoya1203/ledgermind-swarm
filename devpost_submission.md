# Devpost submission — copy-paste pack

**Zyrelyx Global AI Hackathon · Project: LedgerMind Swarm**

Everything below is written to be pasted field by field. Live links appear in the
"Try it out" block; if the GitHub Pages URL differs, replace it there only.

---

## Project name

```
LedgerMind Swarm
```

## Elevator pitch (≤ 200 characters)

```
Four autonomous agents that parse messy invoices, block sanctions hits and duplicate payments, plan FX hedges and settle under idempotency — with deterministic guardrails no model can override.
```

## Thumbnail / gallery suggestion

- Thumbnail: dashboard run view (KPI row + pipeline + decision queue).
- Gallery: 1) findings table with a sanctions block, 2) audit tab showing the chain broken at record #7, 3) treasury ladder with the EUR hedge proposal.

---

## Inspiration

Treasury teams are being sold "autonomous agents" that are really chat wrappers with a payment button. The failure mode is arithmetic: a model that is 97% right about a $2.4M sanctions payment loses $2.4M. Meanwhile the systems that *are* trusted — rule engines, ERP approval matrices — cannot read an invoice that arrived as a scanned PDF with a European decimal comma.

We wanted the thing that sits between them: software that can read the mess, reason about it, and still be something a risk officer would sign off on. That meant treating the language model as a **witness, not a judge** — and building the deterministic machinery that deserves the final say.

## What it does

LedgerMind Swarm ingests a payables batch — JSON, CSV, pipe-delimited bank exports, free-text invoices, OCR scans — and drives every item to a defensible disposition through four agents:

1. **Parser & Normalizer** turns each document into one `NormalizedTxn` contract: locale-aware amounts (`12.480,00` vs `12,480.00`), currency aliases, ISO/named/slashed dates, legal-suffix normalisation, KYC entity resolution, and a confidence score with an explicit issue list. Documents below 0.35 confidence are **quarantined instead of guessed at**; below 0.55 they can never be released.
2. **Compliance & Anomaly Guard** runs ten deterministic detectors in parallel — duplicate invoice references, near-duplicates inside a 45-day window, robust z-score amount outliers, single and cumulative counterparty limits, sanctions screening with alias and near-miss bands, structuring just under the straight-through limit, document quality, settlement calendar, FX exposure.
3. **Treasury & FX Strategist** applies a total disposition ladder (`BLOCK > ESCALATE > dual control > single approver > HOLD > APPROVE`), projects 30-day liquidity, sweeps surplus currency, defers low-priority payments, and prices a forward hedge for the currency shortfall.
4. **Audit & Execution** appends every decision to a SHA-256 hash chain with a Merkle checkpoint, then settles approved items under idempotency keys and delivers a webhook with bounded retries.

A language model is **optional** and always subordinate. Its proposal is schema-checked and policy-checked; a single violation rejects the whole payload, the deterministic decision stands, and the divergence is written into the audit trail. The product is fully functional with zero API keys.

In the built-in `quarter-close` batch: 12 documents, 4 currencies, 2 quarantined, 19 findings, 4 straight-through releases, 1 document hold, 5 escalations, 2 hard blocks (a sanctions hit and a re-submitted invoice), a EUR 159,400 forward proposal, and a funding gap covered by a currency sweep. Every number in that sentence is computed, not narrated.

## How we built it

**Backend.** Python 3.11+, FastAPI, pydantic contracts at every agent boundary. The orchestrator is a small DAG executor (Kahn topological sort, bounded `ThreadPoolExecutor`, optional-node semantics) running an 18-node graph: `preflight → parse → 10 rule nodes → guard.join → treasury → audit → settle → webhook → close`. A failing rule degrades the guard stage; it never stops the batch. A failing treasurer fails closed: everything is held.

**Determinism as a design constraint.** Money is integer minor units with `Decimal` conversion — no float ever touches a policy comparison. Transaction and finding ids are SHA-256 over their inputs, so the same batch produces byte-identical decisions across runs; a test asserts it. Rule results are assembled in graph order, not completion order.

**Guardrails.** `llm/guardrails.py` gives the model a narrow envelope: it may *raise* a severity, never lower one; it may never release a transaction with a hard finding; it may only hedge a currency the engine flagged; it may only defer an already-approved payment. Violations reject the payload entirely. Failure handling is explicit — 429/5xx/timeout get backoff with jitter and bounded retries, permanent errors skip retry, a circuit breaker opens after repeated failures, invalid JSON falls back after one attempt.

**Audit.** Each record commits to `sha256(seq | ts | run_id | type | actor | payload_hash | prev_hash)` and is HMAC'd with the run secret. Mutating a payload breaks that record and every later link; re-hashing without the secret fails the HMAC. A Merkle root over all leaf hashes is exported as the run's checkpoint.

**Frontend.** A dependency-free ES-module dashboard with no build step, deployed as static files. Because GitHub Pages cannot run Python, the browser runs a mirror of the same pipeline — and `scripts/check_web_parity.py` loads it into QuickJS and asserts identical transaction ids, dispositions and finding counts against the Python engine for all three scenarios. The dashboard shows that parity result in its footer.

**Verification.** 174 pytest tests in ~2 seconds, no network: parsing pathologies, each of the ten rules (including legitimate look-alikes that must *not* block), every rung of the disposition ladder, funding and hedge arithmetic, tamper and re-forge detection, DAG cycles and optional-node failure, fault-injected partial runs, settlement idempotency, six guardrail rejections, and the HTTP surface.

**Demo.** Frames rendered with PIL, narration synthesized with edge-tts, assembled with ffmpeg — the video is generated by a script in the repository, so it can be regenerated after any change.

## Challenges we ran into

- **Keeping a model useful without letting it move money.** The hard part was not prompting; it was writing the validator that decides what a proposal is allowed to mean. We ended up with a "hard finding" class that no payload can relax, and an all-or-nothing rejection rule, which is far easier to reason about than partial acceptance.
- **Mirroring an engine across runtimes.** The first parity run failed on three of three scenarios. The causes were real bugs, not cosmetic: Python's `date.weekday()` (Monday = 0) versus JavaScript's `getUTCDay()` (Sunday = 0); difflib's `SequenceMatcher.ratio()` versus a Levenshtein ratio, which moved a sanctions near-miss out of the review band; and a Python regex whose `\s*` crossed a newline and swallowed the first three letters of the next line into a currency code, changing transaction ids. The parity script is what caught all three.
- **Determinism under concurrency.** Ten rules run in parallel but dispositions must be reproducible, so results are keyed by rule name and rejoined in graph order, and ids are content hashes rather than counters.
- **Trusting the audit chain.** A test caught a real defect: the record timestamp was read twice (once for the hash input, once for the stored record), so every chain verified as "hash mismatch" on its own first record. The fix is one line; without the test the whole feature would have shipped broken.

## Accomplishments that we're proud of

- A treasury pipeline that is **fully functional with zero API keys**, and whose model layer can be deleted without losing a single capability.
- A hash chain that is genuinely tamper-evident, including against a re-forged chain, with a live "tamper record #7" control in the UI.
- **Automated parity** between a Python engine and a browser mirror — three scenarios, identical ids and dispositions — reported in the product's own footer.
- 174 tests that include the unhappy paths: fault-injected parser, failed treasurer, broken rule, expired circuit, rejected model proposals.
- A policy that is data, versioned and digest-hashed into every audit record, so "what were the limits on that day?" is answerable.

## What we learned

- **The contract between advice and authority is the product.** Everything interesting lives in the validator, not the prompt.
- Determinism is not free and must be tested for: ids, ordering, timestamps, hash inputs. Most of our subtle bugs were determinism bugs.
- Cross-runtime mirrors are only safe with an automated oracle. Without the parity script the browser demo would have quietly lied.
- Fail-closed is a design decision you have to make once, in the type system and the ladder, or it becomes a per-feature debate.

## What's next

- Real rails: ISO 20022 `pain.001` / SWIFT MT103 adapters, ERP connectors (NetSuite, SAP), and a bank sandbox instead of the in-memory settlement simulator.
- Per-tenant policies with maker–checker UI, SSO/RBAC, and four-eyes approval on the escalation queue.
- WORM export of the audit chain (S3 Object Lock) and scheduled Merkle checkpoints to an external notary.
- An evaluation harness for advisory quality: precision/recall of model-raised flags against settled outcomes, so the model earns more autonomy empirically — never structurally.
- Streaming ingestion and per-counterparty cash-flow forecasting with seasonality.

## Built with

```
python, fastapi, pydantic, pytest, httpx, uvicorn, javascript, es-modules, html, css,
github-pages, ffmpeg, pillow, edge-tts, quickjs, openai, anthropic, mit-license
```

## Try it out

```
Live demo    https://hoya1203.github.io/ledgermind-swarm/
Source       https://github.com/Hoya1203/ledgermind-swarm
Video        https://github.com/Hoya1203/ledgermind-swarm/blob/main/demo.mp4
API (local)  cd backend && pip install -r requirements.txt && uvicorn app.main:app --port 8000
```

Try this in the live demo, in order:

1. Press **Run batch** with `quarter-close` selected. Watch the pipeline, event log and decision queue fill in.
2. Open **Findings** — `SANC-001` and `DUP-001` are hard blocks; `STR-001` catches three payments structured under the limit.
3. Click the sanctioned item — the inspector shows the rule ids, evidence and the exact policy path to `BLOCK`.
4. Open **Audit chain** → **Tamper record #7**. The chain breaks at record 7 and every later link fails verification.
5. Switch the model advisory to **Offline engine**, tick *Inject an over-permissive proposal*, and run again: the proposal is rejected by the guardrail and the deterministic decision stands.

## Testing instructions

```bash
cd backend
python3 -m pip install -r requirements.txt
python3 -m pytest                 # 174 tests, ~2s, no network

# browser mirror parity (Python engine ↔ web/assets engine)
cd ..
python3 scripts/export_web_data.py
python3 scripts/check_web_parity.py    # expects: parity: PASS
```

API smoke test:

```bash
curl -s -X POST localhost:8000/api/runs \
  -H 'content-type: application/json' \
  -d '{"scenario_id":"quarter-close","async_run":false}' | tee /tmp/run.json
curl -s localhost:8000/api/runs/$(python3 -c "import json;print(json.load(open('/tmp/run.json'))['run_id'])")/audit
```
