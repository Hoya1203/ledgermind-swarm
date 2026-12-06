# LedgerMind Swarm

**Autonomous multi-agent treasury & risk operations. Deterministic guardrails first, model advisory second.**

Four agents read a messy payables batch — invoices in JSON, CSV, bank pipes and free text — and drive every item to a defensible disposition: straight-through release, hold for documents, escalation with a named approver, or a hard compliance block. Every step is hashed into a tamper-evident audit chain. It runs with **zero API keys**: the deterministic engine is the product, and a language model is an optional advisor that can never move money on its own.

```
live demo   https://hoya1203.github.io/ledgermind-swarm/
api         backend/  ·  FastAPI + pytest  ·  174 tests
web         web/      ·  dependency-free ES modules, mirrors the engine byte-for-byte
```

---

## Why this exists

Treasury teams are being sold "autonomous agents" that are really chat wrappers with a payment button. The failure mode is obvious: a model that is 97% right about a $2.4M sanctions payment is a model that loses $2.4M.

LedgerMind Swarm inverts the usual order. **Deterministic code decides; the model is invited to comment.** Rules produce findings with evidence and severities. A disposition ladder maps those findings to release paths. Only then does an optional LLM see the facts — and its output is validated against the same policy, rejected on any violation, and recorded as a divergence when it disagrees. If the provider times out, rate-limits, or returns garbage, the run continues on the deterministic path and says so in the audit trail.

## Architecture

```
                         ┌───────────────────────────── LedgerMind Swarm ─────────────────────────────┐
  documents              │                                                                            │
  ──────────┐            │   preflight ──► parse ──┬──► dup.reference ─┐                              │
  JSON      │            │     policy      │      ├──► dup.near      │                              │
  CSV       ├───────────►│     digest      │      ├──► anomaly       ├──► guard.join ──► treasury ──┐ │
  pipe      │            │     input       │      ├──► limits        │      (LLM advisory,          │ │
  free text │            │     digest      │      ├──► sanctions     │       guardrailed)           │ │
  ──────────┘            │                 │      ├──► structuring   │                              │ │
                         │                 │      ├──► data-quality  │                              │ │
                         │                 │      ├──► calendar      │                              │ │
                         │                 │      ├──► round-amount  │                              │ │
                         │                 │      └──► fx-exposure   ┘                              │ │
                         │                 │                                                        │ │
                         │                 └──► 10 rules fan out in parallel, then join              │ │
                         │                                                                            │
                         │   treasury ──► audit.attest ──► execute.settle ──► execute.webhook ──► close │
                         │   (liquidity,     (hash-chain     (idempotent        (retry with            │
                         │    FX hedge,       checkpoint)      settlement)        backoff)             │ │
                         │    deferrals)                                                              │ │
                         └────────────────────────────────────────────────────────────────────────────┘
```

The run graph is 18 nodes with a genuine fan-out/fan-in. `backend/app/orchestrator/dag.py` is a small, cycle-safe executor with bounded parallelism and optional-node semantics: a failing rule degrades the guard stage, it does not stop the batch.

### The four agents

| # | Agent | Responsibility | Deterministic core |
|---|-------|----------------|--------------------|
| 1 | **Parser & Normalizer** | JSON / CSV / pipe / free-text documents → one `NormalizedTxn` contract, with a confidence score and an explicit issue list | format detection, locale-aware amount parsing (`12.480,00` vs `12,480.00`), currency aliases, date formats, legal-suffix normalisation, KYC entity resolution |
| 2 | **Compliance & Anomaly Guard** | 10 rules over the normalised batch, in parallel, joined by severity | duplicate invoice refs, near-duplicates inside a 45-day window, robust z-score amount outliers, single + cumulative counterparty limits, sanctions screening with alias/near-miss bands, structuring below the STP limit, data quality, settlement calendar, FX exposure |
| 3 | **Treasury & FX Strategist** | disposition ladder + 30-day liquidity projection, deferral plan, FX forward proposals | precedence: `BLOCK > ESCALATE > dual-control > single-approver > HOLD > APPROVE`; MAD-based risk score; forward rate = spot × (1 + bps·tenor/360) |
| 4 | **Audit & Execution** | hash-chained attestation, idempotent settlement, retrying webhook | SHA-256 chain (`prev_hash` + payload hash), Merkle checkpoint, HMAC-bound records, idempotency keys, exponential backoff with jitter |

## The guardrail layer (the part that matters)

`backend/app/llm/guardrails.py` validates every model payload against both the stage schema **and** the deterministic result:

- a proposal may **raise** a severity, never lower it;
- a transaction carrying a **hard** finding (sanctions match, confirmed duplicate) can never be proposed for release;
- a hedge currency must be one the engine flagged; a deferred transaction must already be approved;
- a violation rejects the **entire** payload — there is no partial application — and the run records `{rejected_payload, reason, winner: "deterministic"}`.

Failure handling is explicit and tested:

| Condition | Behaviour |
|---|---|
| provider 429 / 5xx / timeout | exponential backoff + jitter, bounded attempts, `llm_retries_total` |
| permanent 4xx (bad key) | no retry, immediate fallback |
| circuit open | skip provider, straight to deterministic |
| invalid JSON | one bounded retry, then fallback |
| guardrail violation | reject, log divergence, deterministic wins |
| no provider / no key | deterministic heuristic provider — full functionality |

## Audit chain

Every run appends ordered records (`run.created`, `parser.completed`, each high finding, each decision, settlement, attestation, `run.closed`). Each record commits to `sha256(seq | ts | run_id | type | actor | payload_hash | prev_hash)` and is HMAC'd with the run secret.

- **Tamper-evident:** mutating any payload breaks that record and every hash after it.
- **Re-forge detection:** re-hashing a payload without the secret fails the HMAC check.
- **Checkpointing:** a Merkle root over all leaf hashes gives one 32-byte value to export.
- Try it live: the Audit tab has a *Tamper record #7* button that shows the chain breaking at exactly that record.

## API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/health` | liveness, policy version + digest |
| `GET` | `/api/policy` | the full numeric policy (no secrets) |
| `GET` | `/api/scenarios` | built-in batches |
| `POST` | `/api/runs` | submit a batch (`scenario_id` or inline `documents`) |
| `GET` | `/api/runs/{id}` | snapshot: stages, transactions, findings, decisions, treasury |
| `GET` | `/api/runs/{id}/events?after=` | ordered event stream (cursor) |
| `GET` | `/api/runs/{id}/audit` | records + verification (`?tamper_seq=` for the demo) |
| `POST` | `/api/runs/{id}/audit/verify` | recompute the chain |
| `GET` | `/api/metrics` | Prometheus text exposition |

```bash
curl -s -X POST localhost:8000/api/runs \
  -H 'content-type: application/json' \
  -d '{"scenario_id":"quarter-close","async_run":false}'
```

## Run it locally

```bash
cd backend
python3 -m pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000     # serves the API and web/
python3 -m pytest                             # 174 tests
```

Without a server, open `web/index.html` through any static server — the dashboard runs the entire pipeline in the browser with no keys.

```bash
python3 scripts/export_web_data.py    # regenerate the browser bundle from Python
python3 scripts/check_web_parity.py   # assert the mirror matches Python (3/3 scenarios)
```

## Test coverage

174 tests, ~2 seconds, no network:

- **parsing** — locale amounts, ambiguous dates, NFKC folding, format detection, quarantine paths, stable ids across replays
- **rules** — each of the 10 rules, including alias attacks and legitimate look-alikes that must *not* block
- **treasury** — every rung of the disposition ladder, funding-gap sweeps, deferral selection, hedge arithmetic
- **audit** — payload tamper, re-forged chain, sequence gaps, wrong secret, Merkle odd-leaf counts, JSONL persistence
- **orchestration** — DAG cycles, optional-node failure, required-node skip, parallel fan-out, fault-injected partial runs, fail-closed holds, cross-run determinism, settlement idempotency
- **llm boundary** — retries, permanent errors, circuit breaker, rate limiter, six guardrail rejection cases
- **api** — status codes, cursor paging, 404/422, tamper demo

```
$ python3 -m pytest
174 passed, 1 warning in 1.84s
```

## Judging criteria → what to look at

| Criterion | Where it lives |
|---|---|
| **Technical architecture & depth (35%)** | DAG executor with fan-out/fan-in and optional nodes; 10 rules as pure functions; structured JSON contracts at every agent boundary; state machine with illegal-transition guards; retry/ratelimit/circuit-breaker; 174 unit tests; observable metrics |
| **Innovation (25%)** | Deterministic-first inversion with a *hard* finding class that no model output can relax; guardrail divergence logging; the browser mirror is verified against the Python engine on load |
| **Real-world utility (25%)** | Real payables batch: duplicate re-submission, sanctions hit, new vendor above limit, structuring pattern, OCR document with no beneficiary, weekend value date, FX shortfall, funding gap |
| **Execution & demo clarity (15%)** | Static, keyless live demo with streaming event log, per-item policy path, live chain verification and tamper demo; 60-second walkthrough video; this README |

## Design decisions worth defending

**Money is integer minor units.** Every amount is stored as cents/won in `Decimal`-computed conversions. No floats touch a policy comparison.

**The browser mirror is real, and checked.** The static demo re-implements the pipeline in ES modules because GitHub Pages cannot run Python. `scripts/check_web_parity.py` runs the browser engine in QuickJS and asserts identical transaction ids, dispositions and finding counts for all three scenarios. If they diverge, the footer badge says so — it is not a mock.

**Fail closed.** A treasury failure holds everything. A parser failure quarantines the batch instead of guessing. The only path to `APPROVE` is a fully evaluated one.

**The model is optional, and that is a feature.** Removing the LLM removes zero capability; it removes a courtesy. That property is what makes the system auditable, and it is tested by running the whole suite with no provider configured.

**Quarantine over guessing.** Documents below 0.35 confidence never enter the pipeline; below 0.55 they can never be released. Two documents in the demo batch are quarantined on purpose — one is a truncated JSON body, one has no monetary payload.

## Project layout

```
backend/app/
  agents/        parser (normalisation) · rules (10 detectors) · treasury (ladder + plan)
  orchestrator/  dag · state machine · nodes (the 18-node graph) · store · engine
  llm/           provider protocol · deterministic provider · OpenAI/Anthropic · guardrails · router
  audit/         hash chain + Merkle checkpoint + verification
  execution/     sandbox bank (idempotency) · webhook dispatcher (retry)
  domain/        pydantic contracts · policy (data, versioned) · scenarios
  api/           FastAPI surface
web/             the dashboard (ES modules, no build step, no dependencies)
data/scenarios/  three batches, including a deliberately hostile one
docs/            published copy of web/ for GitHub Pages
scripts/         export_web_data · check_web_parity · publish_web · make_demo_video
```

## Scenarios

| id | What it exercises |
|---|---|
| `quarter-close` | 12 documents, 4 currencies: duplicate re-submission, sanctions hit, new vendor over limit, structuring trio, OCR item with no beneficiary, two quarantined docs, FX shortfall, funding gap |
| `clean-run` | three well-formed invoices — the interesting property is restraint: everything clears |
| `sanctions-stress` | two confirmed hits, one near-miss inside the review band, one alias attack, one legitimate look-alike that must clear |

## License

MIT — see [LICENSE](LICENSE).
