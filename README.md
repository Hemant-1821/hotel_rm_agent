# Hotel RM Agent

[![CI](https://github.com/Hemant-1821/hotel_rm_agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Hemant-1821/hotel_rm_agent/actions/workflows/ci.yml)

**An AI revenue manager for hotel General Managers.** Ask it "*Are we too dependent on OTAs in July?*" or "*What changed in the last 7 days?*" and it answers like a revenue manager would in a morning briefing: one number up front, the driver behind it, the risk, and a concrete action.

It is built on **LangChain Deep Agents** over a **Postgres semantic layer**, fed by a **Playwright ETL** that scrapes a client-rendered reservations site.

> Originally built as a take-home AI engineering challenge (June 2026); since cleaned up and extended as a standalone project.

![Chat UI](docs/images/chat.png)

---

## Why this is harder than "LLM + SQL"

Hotel reservation data has traps that make naive text-to-SQL answers confidently wrong:

| Trap | What goes wrong | How this project handles it |
|---|---|---|
| **Grain**: one row per *reservation × stay night* | `COUNT(*)` triples a 3-night stay; `SUM(adr_room)` repeats per night | Tools use `COUNT(DISTINCT reservation_id)`, `SUM(number_of_spaces)`, ADR = revenue ÷ room nights |
| **Default "on-the-books" filters** | Cancelled and provisional rows inflate revenue | Encoded once in SQL views, so no tool can forget them |
| **Two date axes** | Pickup questions need `create_datetime`, OTB needs `stay_date` | Separate tools; pickup windows use Europe/London midnight → UTC |
| **Effective-dated segments** | Market codes get re-classified mid-year | Lateral join on `market_macro_group_history` by stay date |
| **Point-in-time OTB** | "What did July look like on 1 June?" must resurrect later cancellations | Dedicated tool, gated behind **human approval** |

The model is **never given a `run_sql` tool**. It can only call five typed, documented tools that read from the semantic views.

---

## Architecture

```mermaid
flowchart LR
    subgraph ETL["ETL (Playwright)"]
        S[Client-rendered<br/>reservations site] -->|intercept JSON<br/>server actions| X[extract.py]
        X --> T[transform.py<br/>explode to stay-night grain]
        T --> L[load.py<br/>idempotent load + manifest]
    end

    L --> DB[(Postgres<br/>reservations + lookups)]
    DB --> V[Semantic views<br/>vw_stay_night_base<br/>vw_all_posted<br/>vw_segment_stay_night]

    subgraph Agent["Deep Agent (Claude Sonnet)"]
        M[Main RM agent<br/>planning · memory] -->|delegates| SA[segment-analyst<br/>subagent]
        M --> TL[5 typed tools]
        SA --> TL2[segment tools]
        SK[9 RM skills<br/>thresholds + actions] -. on demand .-> M
        SK -.-> SA
        TL -->|get_as_of_otb| H{{Human approval<br/>interrupt_on}}
    end

    V --> TL
    V --> TL2
    UI[FastAPI + SSE chat UI<br/>live reasoning panel] <--> M
    H <-->|Approve / Reject| UI
```

### Components

| Layer | What it does | Key files |
|---|---|---|
| **ETL** | Playwright drives a client-rendered SPA and intercepts its server-action JSON responses (instead of scraping HTML). Expands each reservation into one row per stay night, reconciles unknown lookup codes with placeholders, loads idempotently, and writes a SHA-256 scrape manifest + load fingerprint as proof of completeness. | `etl/`, `scripts/compute_load_fingerprint.py` |
| **Semantic layer** | Three views own every business-rule filter. Tools may only read views, enforced by a test. | `sql/VIEWS.sql`, `tools/METRIC_DEFINITIONS.md` |
| **Tools** | `get_otb_summary`, `get_segment_mix`, `get_pickup_delta`, `get_as_of_otb`, `get_block_vs_transient_mix`, each validating inputs, binding parameters, and documenting the grain of every number it returns. | `tools/` |
| **Skills** | Nine [Agent Skills](https://docs.langchain.com/oss/python/deepagents/overview) loaded on demand. Five encode commercial judgment: OTA share > 35% → HIGH risk with commission exposure maths; block business > 60% → dependency flag; zero pickup inside 30 days → CRITICAL; room-type ADR floors; cancellation-rate bands. | `skills/*/SKILL.md` |
| **Agent** | Deep Agents graph with planning (`write_todos`), a `segment-analyst` subagent scoped to two tools, a checkpointer for multi-turn memory, and graph-level HITL on the point-in-time tool. | `agent/` |
| **Web UI** | FastAPI with signed-cookie auth, Server-Sent Events over `fetch` + `ReadableStream`, a live "agent reasoning" panel showing tool calls, and Approve/Reject buttons that resume the paused graph. | `server/` |

More detail: [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Design decisions worth calling out

- **HITL at graph level, not inside the tool.** `interrupt_on={"get_as_of_otb": True}` pauses the graph *before* the tool runs. The tool stays a pure function that is easy to test. A test drives the compiled graph with a scripted fake LLM and proves a rejected call never touches the database.
- **Views over prompts for correctness.** Telling the model "remember to exclude cancellations" is fragile. Putting the filter in `vw_stay_night_base` makes it impossible to forget.
- **Skills encode judgment, not just definitions.** The difference between a dashboard and a revenue manager is knowing that 38% OTA share is a problem and what to do about it.
- **Proof-carrying ETL.** `SCRAPE_MANIFEST.json` hashes every scraped reservation ID, and `LOAD_PROOF.json` fingerprints the loaded table, so completeness can be checked rather than assumed.

---

## Running locally

**Prerequisites:** Python 3.12+, Docker, an Anthropic API key.

```bash
git clone https://github.com/Hemant-1821/hotel_rm_agent && cd hotel_rm_agent
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
playwright install chromium          # only needed for the ETL

cp .env.example .env                 # fill in ANTHROPIC_API_KEY, CHAT_PASSWORD, SESSION_SECRET

docker compose up -d                 # Postgres with schema.sql applied
psql "$DATABASE_URL" -f sql/VIEWS.sql
python -m etl.pipeline               # scrape → transform → load
uvicorn server.app:app --reload      # http://localhost:8000
```

### Tests

```bash
pytest -q
```

The suite runs fully offline, with no database and no API calls. It covers:

- **Tools**: input validation, month boundaries, view-only access, share/ADR maths, London-time pickup windows, point-in-time cancellation logic.
- **Skills**: spec-compliant layout and frontmatter, discovery by deepagents, presence of thresholds and actions.
- **Agent**: exact tool surface, subagent scoping, and end-to-end HITL pause/reject with a fake LLM.
- **ETL**: grain expansion, typing, FK placeholder reconciliation, manifest hashing.
- **Web**: auth gate, login flow, cookie tampering, `/health`.

---

## Example questions

- What revenue is on the books for July, and which room type has the best ADR?
- Which segments are driving August? Are we too dependent on OTAs?
- What changed in the last 7 days for future stays?
- How much of July is group business, and which companies dominate it?
- Compare July's OTB today against what we had on 1 June. *(triggers approval)*

---

## Tech stack

Python · LangChain Deep Agents · LangGraph · Claude Sonnet · PostgreSQL · Playwright · FastAPI · SSE · pytest · GitHub Actions
