# AGENTS.md

Context for AI agents working in this repo. Read this first, then open only the files a task needs.
Keep this file short and current: update the status section when a phase lands.

## What this project is

A personal PoC: a WhatsApp bot for an English-language digital-nomad group. It receives group
messages from a self-hosted **OpenWA** gateway, decides what to do with them, and replies through
OpenWA. Two things are being built:

1. **Event scheduling** — `schedule-event` extracts structured event details with an LLM and stores them.
2. **Community knowledge assistant** — a router classifies messages, and questions about taxi,
   doctors, housing or sports are answered from a RAG knowledge base built from Google Docs.

The bot is a **Python 3.13 / FastAPI** service. OpenWA is a separate Node.js gateway (Docker) and is
vendored in `OpenWA/` at a pinned commit; do not modify it.

## Current status

| Phase | Scope | Status |
| --- | --- | --- |
| 1 | Command layer refactor (`!` fast path, `handle_message`, pre-filter) | **done** |
| 2 | Router interface, eval set, Jev + embedding routers, `scripts/eval_router.py` | **done** |
| 3 | KB ingestion (Google Drive → LlamaIndex → Chroma) | **done** |
| 4 | Retrieval + answer generation | **next** |
| 5 | Wire the router into the webhook | planned |
| 6 | Refresh triggers (daily + `POST /admin/refresh`) | planned |
| 7 | Hardening, memory/latency checks, docs | planned |

Important consequence of the current state: the router is **not wired into replies** yet. `bot/app.py`
still drops non-command messages before `handle_message` runs; Phase 5 removes that early drop.
Until then, `handle_message` ignores normal chat. Do not "fix" this outside Phase 5. The knowledge
base is **CLI-only** until Phase 6: `refresh-kb` rebuilds it, but nothing reads it yet (Phase 4 adds
retrieval, Phase 5 the replies). The KB export is Markdown and keeps prose links/bare URLs for
Phase 4 to pass to the LLM; it only strips image embeds (see the Phase 4 links note below).

## Read-on-demand map

| File | What it gives you | Read it when |
| --- | --- | --- |
| `README.md` | User-facing setup, behaviour, config tables, troubleshooting | You need to run the stack or understand a setting |
| `ai/whatsapp-bot-rag-implementation-plan.md` | Authoritative roadmap, fixed decisions, per-phase acceptance criteria. **Local only (`ai/` is gitignored).** | Before starting or changing any phase |
| `bot/app.py` | FastAPI webhook: HMAC, group/session filters, de-dup, background processing, `/health` | Touching the webhook or startup |
| `bot/pipeline.py` | `handle_message` stages: fast path → pre-filter → router seam | Changing message flow |
| `bot/commands.py` | Command regex, event persistence, WhatsApp reply formatting | Changing commands or replies |
| `bot/extraction.py` | Event JSON Schema, prompt, validation of model output | Changing event extraction |
| `bot/ai/base.py` | `LLMBackend` contract (`extract_json`) | Adding or changing a provider |
| `bot/ai/*.py` | Claude CLI, Anthropic API, Ollama implementations | Debugging a provider |
| `bot/router/base.py` | `Router` protocol, `RouteResult`, `RouterError` | Changing routing |
| `bot/router/routes.py` | Routes, thresholds, Jev criteria, embedding examples | Tuning routing or adding a route |
| `bot/router/jev_router.py`, `embedding_router.py` | The two router implementations | Debugging routing |
| `bot/rag/drive.py` | Google service-account auth, Doc `modifiedTime` + Markdown export (strips image embeds, keeps text links/bare URLs) | Debugging Drive/credentials |
| `bot/rag/ingest.py` | `refresh_knowledge_base()`: lock, per-Doc diff, `IngestionPipeline`, `RefreshSummary` | Changing ingestion or refresh behaviour |
| `bot/rag/store.py`, `bot/rag/embedding.py` | Chroma + docstore paths; Ollama embeddings and prefixes | Touching KB storage or embeddings |
| `scripts/refresh_kb.py` | CLI wrapper (`uv run refresh-kb [--force]`) | Refreshing the KB by hand |
| `bot/config.py` | All settings and their defaults; `.env` loading rules; `parse_doc_ids` | Adding/reading a config value |
| `bot/models.py`, `bot/db.py`, `migrations/`, `docs/DATABASE.md` | SQLAlchemy models, sessions, Alembic workflow | Changing the schema |
| `bot/openwa_client.py` | Minimal OpenWA REST client | Calling a new OpenWA endpoint |
| `scripts/setup_openwa.py` | Create session, QR, list groups, register webhook | Setting up OpenWA |
| `scripts/try_extract.py` | Test extraction from the terminal | Checking model output |
| `scripts/eval_router.py` | Router accuracy, P/R/F1, confusion, latency | Evaluating routers |
| `tests/` | Pytest suite; all network calls are faked | Any code change |
| `tests/data/router_eval.jsonl` | Labelled router eval set (80 cases) | Tuning the router |
| `tests/data/group_messages.jsonl` | Real group messages tagged by route; source for eval cases (gitignored) | Adding realistic eval cases |
| `tests/test_rag_ingest.py`, `test_rag_drive.py` | KB refresh, Drive and doc-id parsing, faked and offline | Changing the knowledge base |
| `docs/jev-notes.md` | Jev install, API shape, latency/memory measurements | Working on Jev |
| `.env.example` | Every supported environment variable | Adding config |

## Commands

```bash
uv sync
uv run alembic upgrade head          # create/update DB tables before running the bot
uv run pytest -q                     # full suite; no network required
uv run uvicorn bot.app:get_app --factory --host 0.0.0.0 --port 8000
uv run try-extract "Team BBQ Saturday 1pm at the park"
uv run python -m scripts.eval_router            # both routers
uv run python -m scripts.eval_router --router jev
uv run refresh-kb                    # knowledge base: only Docs whose modifiedTime changed
uv run refresh-kb --force            # re-export and re-embed every Doc
uv run setup-openwa status          # also: create-session, qr, groups, webhook
```

Jev must be running locally for `ROUTER=jev`: `cd ~/.local/share/jev/jev && ./jev serve`
(see `docs/jev-notes.md`). Ollama must be running for the embedding router, the knowledge base and
`LLM_PROVIDER=ollama`; the KB needs `ollama pull nomic-embed-text`.

## Fixed decisions (from the plan — do not re-debate)

- **Hardware:** MacBook Air M2, 24 GB RAM. Memory is tight; keep the number of loaded models low.
- **Router:** Jev (`jevos-v5`) is primary. The embedding router is a fallback/comparison, behind the
  same `Router` interface.
- **RAG:** LlamaIndex for ingestion/indexing/retrieval **only**. Chroma (local, persistent) as the
  vector store. One Google Doc per category.
- **Generation and extraction:** keep the existing direct HTTP Ollama client. No LangChain, and do
  not use LlamaIndex LLM wrappers for generation.
- **Planned models:** `gemma4:12b-mlx` for generation/extraction, `nomic-embed-text` for embeddings,
  both with `keep_alive=-1`. Embedding prefixes: `search_document: ` for chunks,
  `search_query: ` for questions. `think=false`, capped `num_predict`.
- **Refresh:** per-Doc `modifiedTime`/hash diffing (no chunk-level diffing). Triggers: daily at
  `KB_REFRESH_TIME` and manual `POST /admin/refresh`, sharing one function and one lock.
- **Commands:** `!`-prefixed commands bypass the router. Plain forms stay until Phase 6.
- **KB links (Phase 4):** the Markdown export strips only image embeds/image URLs; prose links and
  bare URLs stay in the chunks. Retrieval/answer generation must preserve them in the LLM context
  and instruct the model to include the relevant URL in the group reply when the Doc provides one.
- **No-answer reply:** one fixed friendly fallback telling users to update the KB in Google Drive.
- **Language:** English only. The group, Docs, prompts and replies are English.

## After every code change (mandatory)

These are not optional. A change is not complete until both are done.

1. **Update `AGENTS.md`.** If the change adds, removes or alters behaviour, structure, config,
   commands, phases or gotchas, update the relevant section (and the status table when a phase
   lands). If the change truly needs no doc update, say so explicitly in your summary.
2. **Review the tests.** Run `uv run pytest -q`, then read the affected tests and decide what to
   update or add. Cover the new/changed behaviour end to end (the user-visible reply, the stored
   event, the silent ignore, the fallback), not just the internal helper.

### Test philosophy

Tests exist to catch real breakage, not to hit a coverage number.

- Write tests for **real situations the bot will actually see**: a natural event message, a missing
  date or location, a taxi question, an unrelated chat message, a duplicate webhook, a failing
  model, an empty knowledge base.
- Assert on **observable behaviour**: the reply text, what was saved, whether a reply was sent at
  all. Avoid tests that only mirror the implementation or assert on private details.
- Prefer a few meaningful cases over many trivial ones. Do not add tests just to raise coverage.
- Keep the suite fast and offline: fake every network call. A test that needs Jev, Ollama, OpenWA or
  Google running is not acceptable in `uv run pytest`.

## Working agreements

- Small, reviewable steps. One branch and one PR per phase. **Never push to `main`.**
- Read the relevant code before changing it; adapt to existing conventions rather than inventing new ones.
- Keep modules small and single-purpose. Use type hints, `from __future__ import annotations`, and
  frozen dataclasses for value objects (the existing style).
- **Privacy is a hard rule:** never log, print or persist WhatsApp message content. Only extracted
  event fields may be stored. Do not add message text to logs, error messages or analytics.
- Use the fixtures in `tests/conftest.py` (in-memory SQLite). Keep existing tests green and follow
  the test philosophy above.
- Add dependencies only when the phase needs them. Keep the dependency tree minimal.
- Update `README.md` and `.env.example` in the same phase that adds behaviour or config.
- `.env` is the source of truth and **overrides** variables exported in the shell. Never commit
  `.env`, credentials, `*.db`, `data/`, or generated KB files.
- This is a PoC: do not add production features that are not in the plan.

## Gotchas

- `ai/` and `SECURITY_ASSESSMENT.md` are gitignored. The plan is local-only; if it is missing, ask
  the user instead of guessing the roadmap.
- `README.md` predates the SQLAlchemy/Alembic migration. For persistence, trust
  `docs/DATABASE.md` and the code. Run `uv run alembic upgrade head`, not `create_all_tables()`,
  for a real database.
- The webhook returns `200` immediately and does slow work in a background thread. Keep that
  behaviour: a slow model must never time out OpenWA.
- Replies use WhatsApp formatting (`*bold*`, `_italic_`, backticks) and are sent as quoted replies.
- Relative dates are resolved with `EVENT_TIMEZONE` via `Settings.now()`. Always use that instead of
  the machine clock when deciding "today".
- `list-events` only shows events with `date >= today`; past rows stay in the DB.
- The KB is per-Doc, not per-chunk: Drive's `modifiedTime` decides whether a Doc is re-exported.
  `GOOGLE_DOC_IDS` keys must be `taxi`, `doctors`, `housing` or `sports`, and must point at Google
  Docs (Drive export), not uploaded files. A failed Doc keeps its old chunks.
- `uv run refresh-kb --force` first deletes each Doc from the docstore and Chroma, because the
  pipeline would otherwise skip a Doc whose content hash is unchanged. Keep that in mind when
  touching `_forget_docs`.
- Chroma + docstore live in `KB_PERSIST_DIR` (default `data/kb`, gitignored). Deleting the folder
  forces a full rebuild on the next refresh.
- If Jev cannot run locally, or Google credentials are unavailable, or the code contradicts the
  plan, **stop and ask** rather than silently choosing another approach.
