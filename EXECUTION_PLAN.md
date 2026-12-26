# SignalZero: Architecture Review and Execution Plan

Status: implemented and deployed to production (PR #4, merged 2026-12-26). Date: 2026-12-26.
Scope: rebuild SignalZero the way TechPulse 2 was rebuilt: one package, one bundled Postgres with pgvector, settings in a web UI, an in-process scheduler, a small LLM client, and a one-time import of 1.x data.

### Implementation status

| Phase | State | Evidence |
|---|---|---|
| Review | Done | Sections 1 and 2 of this document |
| Backend | Done | `src/signalzero/`; no SQLAlchemy, LangGraph, LangChain, River, Neo4j or Redis use at runtime (the `neo4j` and `redis` packages are imported only by `legacy_import.py`) |
| UI | Done | `src/signalzero/web/static/`, adapted from TechPulse: Dashboard, Signals, Papers, Runs, Settings. Parsed with QuickJS; served and exercised through the API with a live server. Not yet clicked through in a browser. |
| Tests | Done | 130 tests (63 unit, 67 integration); `ruff` clean. They pass locally against Postgres 16 with pgvector 0.6.2 and in CI against the pgvector/pgvector:pg17 service container. |
| Live check | Partly done | Against a local Postgres: `signalzero migrate`, `serve`, `worker`, sign-in, `/api/status`, worker heartbeat, a job queued through the API and run by the worker. A live ingest read 3 papers from arXiv and embedded them; Semantic Scholar answered HTTP 429 to every request from this machine (shared public limit, no key), so live citation fetching is unverified. |
| Deployment | Done and running in production | The CD run after the merge built the image on the VM for the first time, generated `POSTGRES_PASSWORD` and `SECRET_KEY`, copied the Supabase URL to `LEGACY_DATABASE_URL`, removed the `signalzero-api` and `signalzero-scheduler` containers, and started `db`, `app` and `worker`; both passed their health checks. The legacy import succeeded on the first try: 1,344 papers (all with embeddings), 59 signals and 231,999 vocabulary history points from Redis. It imported 0 citations and 0 cross-field baselines, because the 1.x Neo4j database contains no `CITES` relationships at all (Neo4j reported that the relationship type does not exist). `ADMIN_PASSWORD` is not set yet, so the UI refuses sign-in. |

User-facing documentation: [README](README.md), [architecture](docs/architecture.md), [configuration](docs/configuration.md), [operations](docs/operations.md).

---

## 1. What 1.x was

| Part | 1.x | Problems found |
|---|---|---|
| Storage | Supabase Postgres via SQLAlchemy, Neo4j AuraDB (citation graph), Upstash Redis (vocabulary history, caches) | Three hosted services for one person's data. Each had an in-memory or SQLite fallback that returned demo data when the real service was unreachable (`services/database.py`). Embeddings were stored as JSON text, because the `pgvector` package was not installed (it is absent from `uv.lock`). |
| Scheduling | supercronic container running `scripts/main.py` daily at 08:00 and `scripts/weekly_digest.py` on Fridays at 17:00, wrapped by `cron_ping.py` | Schedules changed only with a redeploy. |
| Analysis | LangGraph agent (`core/agent/graph.py`) | See finding 2. |
| API | FastAPI with `X-API-Key` | See findings 5 and 6. |
| Config | `.env` only | Several settings were declared but never read (finding 12). |

## 2. Findings in 1.x

Every finding below was confirmed by reading the 1.x code (`git show bf99d3d:<path>`) and, where noted, by running it.

| # | Finding | Where in 1.x | Effect | Fixed in 2.x by |
|---|---|---|---|---|
| 1 | The vocabulary detector used River's ADWIN on at most 30 daily values. Tested with a flat series followed by a jump, a steady rise, and a backtest spike: ADWIN reported no drift in any of them. | `core/detectors/vocab_drift.py` | The vocabulary detector never produced a signal. | A z-score test against the previous days plus a growth check (`detectors/vocab_drift.py`), with unit tests for short series. River and pandas are no longer dependencies. |
| 2 | The agent raised confidence by 0.1 whenever the brief contained "novel". Its own prompt asks for a section headed "Core Novelty". When confidence stayed under 0.55, the graph looped back and ran the identical prompt again. | `core/agent/graph.py:102,131,150` | Almost every analysed signal got +0.1, so the status was driven by a heading, not by the model's judgement. | The model returns JSON with an explicit assessment (breakthrough, notable, incremental) that sets the adjustment; no retry loop (`pipeline/analyse.py`). |
| 3 | Updating an existing paper read `citation_count` and `reference_count`, but Semantic Scholar returns `citationCount` and `referenceCount`. | `services/ingestion.py:293` | Citation counts were never updated after the first ingest. | Correct keys; covered by `test_ingest_stores_papers_embeddings_and_citations`. |
| 4 | Citations were requested once, on the day a paper was ingested, when it has almost none. The paper endpoint was also asked for `citations.isInfluential` and `citations.contexts`, which Semantic Scholar documents only on its `/citations` endpoint, so the request failed and fell back to an empty result. Confirmed during the production import: the 1.x Neo4j database has no `CITES` relationships at all. | `services/ingestion.py:104` | The citation graph was empty, so the cross-field detector never had data and never produced a signal. | Separate `/citations` request; papers checked within 7 days are skipped; up to `citation_refresh_per_run` older papers are re-checked each run (`pipeline/ingest.py`). |
| 5 | `POST /api/detect` passed the request's database session to a background task, which runs after the session is closed. | `services/api/main.py:268-270` | Manual detection from the API failed or used a closed session. | API triggers queue a job for the worker and answer 202. |
| 6 | `/api/stats` counted three signal types and left out `hn_community`. | `services/api/main.py:241` | HackerNews signals were missing from the counts. | All four types; `test_stats_counts_every_detector`. |
| 7 | Alerts and the agent read `citing_fields`; the detector stored `all_citing_fields`. | `services/notifications.py:44,215,303`, `core/agent/graph.py:47` | The "Citing Fields" line of every cross-field alert, and of the LLM context, was empty. | Reads `all_citing_fields`; `test_alert_shows_citing_fields`. |
| 8 | When the embedding model failed to load, random vectors were stored. | `services/ingestion.py:21-33` | The convergent detector compared noise. | Embedding failures are errors; the paper is stored without an embedding and the run reports it. |
| 9 | arXiv ids were stored with their version (`2412.00001v1`); Semantic Scholar references use the bare id. | `services/ingestion.py` (`get_short_id()`) | Citations between ingested papers did not link up in the graph. | Version suffixes are dropped everywhere, including in the import. |
| 10 | Unreachable Postgres fell back to an empty SQLite file; unreachable Neo4j and Redis fell back to in-memory stores with sample data. | `services/database.py:76-92,112,215` | API requests could return or create demo signals. | No fallbacks: one database, and a clear error when it is down. |
| 11 | A citing paper without a field of study was counted as field "unknown". | `services/ingestion.py` | "unknown" inflated the field spread. | Missing fields are stored as NULL and not counted. |
| 12 | `CROSS_FIELD_INFLUENTIAL_WEIGHT`, `CROSS_FIELD_METHODOLOGY_WEIGHT`, `CROSS_FIELD_BACKGROUND_WEIGHT`, `CROSS_FIELD_ZSCORE_THRESHOLD`, `CROSS_FIELD_BASELINE_WINDOW_DAYS` and `JWT_SECRET_KEY` were declared and never read. | `utils/config.py:48,65-69` | Changing them did nothing. | Removed; documented in [configuration](docs/configuration.md#what-1x-settings-became). |
| 13 | The vocabulary detector recomputed the total token count of all abstracts once per candidate term, and its Redis history keys never expired. | `core/detectors/vocab_drift.py:130` | Slow runs; unbounded Redis growth. | One count per run; `term_history` is purged with the retention period. |

Not fixed, documented: the cross-field detector compares an arXiv category (the paper's origin field) with Semantic Scholar fields of study (citing fields), so its "core AI" discount never applies. Changing it would change every confidence score, so it is left for a separate decision. See the note at the top of [cross-field hardening](docs/cross_field_inflation_hardening.md).

## 3. Target architecture

Same shape as TechPulse 2 (see [architecture](docs/architecture.md) for diagrams):

| Concern | 2.x |
|---|---|
| Processes | `db` (pgvector/pgvector:pg17), `app` (`signalzero serve`, 127.0.0.1:8088), `worker` (`signalzero worker`). One image. |
| Data | Schema `signalzero`: `papers` (with `vector(384)`), `works` and `citations` (the graph), `term_history`, `cross_field_baselines`, `signals`, `http_cache`, `settings`, `job_runs`, `llm_calls`, `runtime_state`. Numbered SQL migrations. |
| Jobs | `pipeline` (daily 08:00, pings `signalzero-daily`), `digest` (Friday 17:00, pings `signalzero-weekly-digest`), `purge` (Sunday 01:00), and manual `ingest`, `detect`, `analyse`. Advisory lock: one job at a time. |
| Settings | Declared once in `settings/schema.py`; saved in the database, encrypted when secret; 1.x environment variable names are read as defaults. |
| LLM | `llm.py`: three OpenAI-compatible slots (Groq, NVIDIA, OpenAI by default) with retries, fallback and a call log. |
| Auth | `ADMIN_PASSWORD` session for the UI; `API_TOKEN`, or the 1.x `SIGNALZERO_API_KEY`, as Bearer or `X-API-Key` for scripts. |
| Port, paths, CD | Unchanged: port 8088, `$HOME/apps/signalzero`, SSH as `SSH_USER`, `DOTENV_FILE` secret. |

## 4. Behaviour changes to expect after the upgrade

| Change | Why it matters |
|---|---|
| The vocabulary detector now fires. | New alerts of a type you have not seen before. At most `max_analysis_per_run` (5) briefs per run, deduplicated per term for 7 days. If it is too chatty, raise *Vocabulary: minimum mentions* in Settings → Detection. |
| Confidence moves by the model's assessment, not by keywords. | Expect fewer signals marked `growing`. |
| More Semantic Scholar requests per run (two per paper, plus refreshes). | Without an API key, a run takes a few minutes longer, and HTTP 429 from the shared pool makes the ingest stage, and so the daily Healthchecks ping, report failure while papers and other detectors still work. A free key avoids this. |
| Signals are alerted once, after their brief; imported signals are never alerted again. | No duplicate alerts after the migration. |
| Alert and digest text has no emojis. | Matches the coding standards. |
| `POST /api/detect`, `/api/ingest`, `/api/digest` return 202 and queue a job. | Scripts that waited for the result must poll `GET /api/runs`. |
| `scripts/run_backtest.py` is gone. | It ran against the in-memory demo stores. |

## 5. Upgrade procedure

1. Add `ADMIN_PASSWORD` to the `DOTENV_FILE` secret (or once to `.env` on the server; `deploy.sh` keeps it when the secret does not set it).
2. Merge to `main`. The CD job runs `deploy.sh`, which keeps generated secrets across `.env` rewrites, copies the Supabase `DATABASE_URL` to `LEGACY_DATABASE_URL`, removes the `signalzero-api` and `signalzero-scheduler` containers, starts `db`, `app` and `worker`, and runs `signalzero import-legacy --once` (Supabase, then Neo4j and Redis when their variables are set).
3. Check the dashboard, then the Signals page for imported signals.
4. Once satisfied, remove the 1.x variables and retire Supabase, AuraDB and Upstash. See [operations](docs/operations.md#upgrading-from-signalzero-1x).

Acceptance: `/health` 200, worker healthy, the import summary shows non-zero papers and signals, and the next 08:00 run pings `signalzero-daily`.

## 6. Risks and open items

| Item | Mitigation |
|---|---|
| `ADMIN_PASSWORD` is not set in production. | Add it to `~/apps/signalzero/.env` on the server and run `docker compose up -d`, or add it to the `DOTENV_FILE` secret and redeploy; `deploy.sh` keeps it either way. |
| The generated `POSTGRES_PASSWORD` and `SECRET_KEY` exist only in the server's `.env`. | Keep a copy of that file off the server; without them the database does not open and saved secrets cannot be decrypted. |
| The citation graph starts empty. | The 1.x graph had nothing to import. Each run fetches citations for new papers and re-checks up to `citation_refresh_per_run` older ones, so it fills over the following days. Cross-field signals will appear only after that. |
| Semantic Scholar rate limits. | Request a key; the ingest stage stops after three consecutive failures instead of waiting through every paper. |
| Mixed taxonomies in the cross-field detector. | Documented above; a deliberate follow-up. |
| The UI has not been checked in a browser. | It reuses TechPulse's tested helpers and settings forms; the new Signals and Papers pages call endpoints covered by the API tests. |
