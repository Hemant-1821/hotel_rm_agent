# Architecture — Hotel RM Agent

**Model:** `anthropic:claude-sonnet-4-6` (main agent and subagent)

---

## 1. ETL boundary

- **Extract:** Playwright (headless Chromium) — data site is a client-rendered SPA; `curl` cannot reach it. For reservations, Playwright intercepts the browser's outbound POST API calls (network interception) rather than parsing HTML — the SPA fetches JSON from its own API which is captured directly, 100 records/page with pagination. Reference/lookup data (`/reference` page) is scraped from rendered HTML.
- **Transform:** Arrival→departure exploded into one row per `reservation_id × stay_date` (the fact table grain). Lookup tables (`room_type_lookup`, `market_code_lookup`, `channel_code_lookup`, `rate_plan_lookup`) loaded first so FK constraints hold on insert.
- **Load:** Truncate-reload on `reservations`; lookup tables upserted. Idempotent — re-running produces the same DB state.
- **Verify:** `etl/LOAD_PROOF.json` captures row count, SHA-256 fingerprint (`reservation_stay_status_sha256`), posted-only row count, and `dataset_revision`. Reconciled against the data site's `/verify` page after each load.

---

## 2. Database and views

Three semantic views sit between the tools and the `reservations` fact table. Tools never query the raw table directly — all business-rule filters are centralised in views.

| View | Filter | Used by |
|------|--------|---------|
| `vw_all_posted` | `financial_status = 'Posted'` (includes cancelled) | `get_as_of_otb` |
| `vw_stay_night_base` | Posted + `reservation_status != 'Cancelled'` | All other tools |
| `vw_segment_stay_night` | Base + effective macro group via lateral join on `market_macro_group_history` | `get_segment_mix` |

See `tools/METRIC_DEFINITIONS.md` for grain definitions and the no-raw-table rule.

---

## 3. Tool layer

| Tool | View(s) | Notes |
|------|---------|-------|
| `get_otb_summary` | `vw_stay_night_base` / `vw_all_posted` | Supports `breakdown="room_type"` via join to `room_type_lookup` |
| `get_segment_mix` | `vw_segment_stay_night` | Effective macro group from `market_macro_group_history`, never static column |
| `get_pickup_delta` | `vw_stay_night_base` | Filters on `create_datetime` for new-booking window |
| `get_as_of_otb` | `vw_all_posted` | Point-in-time rebuild; **HITL gated** |
| `get_block_vs_transient_mix` | `vw_stay_night_base` | `is_block` flag; top-N companies configurable |

No `run_sql` tool is exposed to the model. Arbitrary SQL access is disabled to prevent grain violations and filter bypass.

---

## 4. Deep Agents wiring

| Building block | Implementation |
|----------------|----------------|
| **Tools** | 5 named tools above — no raw SQL |
| **Skills** | 9 skills in `skills/<name>/SKILL.md` (Agent Skills spec layout); `SkillsMiddleware` lists their names + descriptions in the prompt and the agent reads the full file on relevance (progressive disclosure) |
| **Subagents** | `segment-analyst` subagent handles deep segment/OTA concentration questions; routed via `task()` tool; inherits parent model |
| **Planning** | `write_todos` used for multi-part GM questions before any tool calls |
| **Memory / filesystem** | `MemorySaver` checkpointer enables multi-turn conversation and HITL state persistence |
| **Human-in-the-loop** | `get_as_of_otb` gated via `interrupt_on={"get_as_of_otb": True}` in `create_deep_agent`; resumes with `Command(resume={"decisions": [{"type": "approve/reject"}]})` |
| **Model & prompt** | `anthropic:claude-sonnet-4-6`; revenue-manager persona with RM answer style, grain rules, and OTB filter defaults in system prompt |

---

## 5. Skill → tool routing matrix

| Skill | Primary tool(s) | Judgment thresholds |
|-------|----------------|---------------------|
| `grain-rules` | `get_otb_summary` | N — formula guardrails only |
| `otb-filters` | all tools | N — filter/date field selection |
| `rm-answer-style` | — | N — persona and answer pattern |
| `ota-concentration` | `get_segment_mix` | **Y** — >35% HIGH, 25–35% MODERATE, <25% HEALTHY |
| `cancellation-pace` | `get_otb_summary` ×2 | **Y** — >20% HIGH, 10–20% MODERATE |
| `pickup-interpretation` | `get_pickup_delta` | **Y** — 0 room nights in 30 days = CRITICAL |
| `block-concentration` | `get_block_vs_transient_mix` | **Y** — block >60% HIGH; single company >30% flag |
| `adr-yield` | `get_otb_summary` | **Y** — Standard <£120, Executive <£180, blended <£140 |
| `skill-index` | — | N — manifest and routing reference |

5 of 9 skills encode judgment (threshold + recommended action).

---

## 6. Tests

`pytest -q` runs offline (no Postgres, no LLM calls) and runs in CI on every push.

| File | Covers |
|------|--------|
| `tests/test_tools.py` | Input validation, half-open month bounds, view-only access (no raw table), share/ADR derivation, London-midnight pickup windows across BST/GMT, point-in-time cancellation predicate, bound parameters |
| `tests/test_skills.py` | `skills/<name>/SKILL.md` layout, spec-valid frontmatter, discovery via deepagents' own loader, thresholds + actions in judgment skills, no references to non-existent tools |
| `tests/test_agent.py` | Exact tool surface, subagent tool scoping, middleware present in compiled graph, **HITL pause before DB access and reject path** driven by a scripted fake LLM |
| `tests/test_etl.py` | Stay-night expansion, typing/NULL normalisation, FK placeholder reconciliation, manifest hashing, RSC payload parsing |
| `tests/test_server.py` | Auth gate on UI + API, login flow, cookie tampering, `/health` |

---

## 7. Deployment topology

- **Database:** Any Postgres 16 (local via `docker-compose.yml`, or hosted) — schema via `schema.sql`, views via `sql/VIEWS.sql`, data via ETL pipeline
- **Agent backend:** FastAPI + uvicorn; agent runs sync in a daemon thread; SSE via `fetch` + `ReadableStream` (not `EventSource` — POST required)
- **Frontend:** Custom Jinja2 templates; login session via `itsdangerous` signed cookie; activity sidebar streams tool/skill events in real time
- **`GET /health`:** Returns `db_fingerprint`, `dataset_revision`, `row_hash`, `financial_status_posted_only_rows` from `LOAD_PROOF.json` + `load_manifest` table
- **Secrets:** `ANTHROPIC_API_KEY`, `DATABASE_URL`, `CHAT_USERNAME`, `CHAT_PASSWORD`, `SESSION_SECRET` from `.env` (see `.env.example`); the server refuses to start without the auth secrets

---

## 8. Out of scope

- No `run_sql` tool — prevents model from bypassing grain and filter rules
- No token-level streaming — SSE streams at the tool-call event level, which is sufficient for RM use
- No rate limiting or multi-user isolation beyond session cookie auth
