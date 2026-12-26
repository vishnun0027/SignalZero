# Architecture

SignalZero 2 is a single-user application: one person, one server, one database. There are no accounts or roles. The security boundary is the single admin sign-in and the API token.

## Components

```mermaid
flowchart LR
    subgraph host["Docker Compose (one VM)"]
        app["app<br/>signalzero serve<br/>FastAPI + static UI"]
        worker["worker<br/>signalzero worker<br/>scheduler + job runner"]
        db[("db<br/>Postgres 17 + pgvector")]
        app --> db
        worker --> db
    end
    you(["You (browser)"]) -->|HTTPS via tunnel or proxy| app
    scripts(["Scripts"]) -->|API token| app
    worker -->|papers| arxiv["arXiv API"]
    worker -->|citations| s2["Semantic Scholar"]
    worker -->|story search| hn["HackerNews (Algolia)"]
    worker -->|OpenAI-compatible API| llm["LLM providers<br/>primary, fallback, last resort"]
    worker -->|webhooks| chat["Slack / Discord"]
    worker -.->|optional| hc["Healthchecks.io"]
```

| Component | Role | Code |
|---|---|---|
| `app` | Web UI, JSON API, `/health` | `src/signalzero/web/` |
| `worker` | Runs cron schedules and jobs queued from the UI or API; writes a heartbeat | `src/signalzero/jobs.py` |
| `db` | All state: settings, papers with embeddings, the citation graph, term history, signals, HTTP cache, job runs, AI call log | `migrations/` |
| CLI | `signalzero` commands for operations and scripting | `src/signalzero/cli.py` |

Both containers run the same image. The worker is the only process that runs jobs, and a Postgres advisory lock guarantees that two jobs never run at once, even when one is started from the CLI.

## Pipeline

```mermaid
flowchart TD
    A[arXiv query] --> I[ingest]
    S2[Semantic Scholar] --> I
    I --> P[(papers + embeddings)]
    I --> G[(works + citations)]
    I --> B[(cross-field baselines)]
    P --> D[detect]
    G --> D
    B --> D
    HN[HackerNews] --> D
    D --> SG[(signals: emerging)]
    SG --> AN[analyse]
    AN -->|brief + assessment| SG2[(signals: growing / emerging / false_positive)]
    SG2 -->|alert once| CH[Slack / Discord]
    SG2 -->|top of the week| DG[weekly digest]
    DG --> CH
```

**Ingest** (`pipeline/ingest.py`) fetches the newest papers for the arXiv query (`papers_per_run`, default 10). arXiv version suffixes are dropped, so `2412.00001v2` and `2412.00001` are one paper everywhere. Each paper is stored, its abstract embedded locally (all-MiniLM-L6-v2, 384 dimensions), and Semantic Scholar is asked for counts, references and citations. Citation context and the `isInfluential` flag exist only on Semantic Scholar's citations endpoint, so that is a second request. Papers checked in the last 7 days are not asked again. Then up to `citation_refresh_per_run` older papers whose citations are more than 14 days old are refreshed, because a new paper has almost no citations on the day it appears. Finally the per-field baselines for the cross-field detector are recomputed. Requests to Semantic Scholar are paced (3.1 seconds apart without a key, 1.05 with one), wait 60 seconds on HTTP 429, and stop after three failures in a row.

**Detect** (`pipeline/detect.py`) runs every detector, even if one fails:

| Detector | Signal when | Deduplicated for | Code |
|---|---|---|---|
| Cross-field | A stored paper is cited from at least `cross_field_min_fields` distinct fields. Confidence combines a Z-score against papers of the same origin field, the spread of *influential* citations, whether citing contexts use the method or only mention it, and the number of influential citations. See [cross-field hardening](cross_field_inflation_hardening.md). | 30 days per paper | `detectors/cross_field.py` |
| Vocabulary drift | A 1 to 3 word term (stopwords removed) in abstracts of the last 14 days has a frequency per 10,000 words more than 2.5 standard deviations above its previous daily values (up to 13; or more than 1 above them when they never varied) and at least 1.8 times their mean. One value is stored per term and day. | 7 days per term | `detectors/vocab_drift.py` |
| Convergent research | At least `convergent_min_cluster_size` papers of the last `convergent_lookback_days` have abstracts with cosine similarity of at least `convergent_similarity_threshold`, share no author, and are unlike older papers. | 30 days per paper | `detectors/convergent.py` |
| HackerNews traction | A paper of the last 14 days has a HackerNews story linking to it with 15 or more points or 10 or more comments. Lookups are cached (24 hours when found, 4 when not). | 14 days per paper | `detectors/hackernews.py` |

Signals are recorded with a transaction-level advisory lock per type, so two runs cannot insert the same subject twice.

**Analyse** (`pipeline/analyse.py`) takes up to `max_analysis_per_run` emerging signals without a brief, highest confidence first. It gives the LLM the source material (abstracts, citing fields, the term and papers using it, the HackerNews post) and asks for a brief and an assessment. A signal whose papers are no longer stored is not sent to the LLM: the brief would be invented. The assessment moves the confidence (breakthrough +0.10, notable 0, incremental -0.15); the status becomes `growing` at 0.8 or more, stays `emerging` at 0.55 or more, and becomes `false_positive` below that. Signals that are still emerging or growing are alerted once, and `notified_at` is set only when a channel accepted the message. A signal that fails three times is left without a brief. Without an AI provider, signals wait and no attempt is counted.

**Digest** (`pipeline/digest.py`) sends the `digest_size` most confident analysed signals of the last 7 days that are not false positives. Discord messages are split to stay within its embed limits; Slack gets one Block Kit message.

**Purge** (`pipeline/purge.py`) deletes papers, their graph nodes and citations, term history, job runs and AI call logs older than `retention_days`, and expired cache entries. Signals are kept.

## Jobs and scheduling

| Job | Does | Default schedule | Healthchecks slug |
|---|---|---|---|
| `pipeline` | ingest, detect, analyse; continues past a failed stage and reports all errors | `0 8 * * *` | `signalzero-daily` |
| `ingest` | read papers and citations | manual | |
| `detect` | run the detectors | manual | |
| `analyse` | write briefs and send alerts (needs an AI provider) | manual | |
| `digest` | send the weekly digest | `0 17 * * 5` | `signalzero-weekly-digest` |
| `purge` | delete data older than the retention period | `0 1 * * 0` | |

The slugs are the ones 1.x pinged, so existing Healthchecks checks keep working. Jobs started from the UI or API are queued in `job_runs` and claimed by the worker within a few seconds; a job that is already queued or running is not queued twice. Schedules are cron expressions in the configured time zone and take effect without a restart. Runs missed while the worker was down are skipped, not replayed. On start, the worker marks runs left `running` by a crash as interrupted. On SIGTERM it stops taking work and lets the current step finish (compose allows 120 seconds).

## Data model

All tables live in the `signalzero` schema (`migrations/001_initial.sql`).

```mermaid
erDiagram
    papers ||--o| works : "arxiv:<id>"
    works ||--o{ citations : "citing_key / cited_key"
    papers }o--o{ signals : "paper_ids"
    papers { bigint id PK
             text arxiv_id UK "no version suffix"
             text title
             text abstract
             text[] authors
             date published_date
             text primary_category
             int citation_count
             timestamptz s2_checked_at
             vector embedding "384" }
    works { text key PK "arxiv:<id> or s2:<paperId>"
            text title
            text primary_field
            date published_date }
    citations { text citing_key PK
                text cited_key PK
                bool is_influential
                text context }
    signals { bigint id PK
              text type
              text subject
              text[] paper_ids
              real confidence
              jsonb details
              text brief
              text assessment
              text status
              int attempts
              timestamptz notified_at }
    term_history { text term PK
                   date day PK
                   real rel_freq }
    cross_field_baselines { text origin_field PK
                            real avg_field_spread
                            real stddev_field_spread }
```

Also: `settings`, `http_cache` (HackerNews lookups), `job_runs`, `llm_calls`, `runtime_state` (worker heartbeat, import record) and `schema_migrations`.

The citation graph that 1.x kept in Neo4j is two tables. A cited or citing paper that was never ingested is a `works` row keyed by its Semantic Scholar id, or by its arXiv id when Semantic Scholar knows one, so references to ingested papers link up. The vocabulary history that 1.x kept in Redis is `term_history`, one value per term and day.

Migrations are numbered SQL files applied in order under an advisory lock and recorded in `signalzero.schema_migrations`. The app and the worker apply them on start, and a failed migration stops start-up.

## API

Everything except `/health` and `/api/health` needs a session cookie (the UI) or the API token (`Authorization: Bearer` or the 1.x `X-API-Key` header).

| Endpoint | Purpose |
|---|---|
| `GET /api/signals?status=&type=&q=&limit=&offset=` | Signals, newest first, as a list (as in 1.x); the total is in `X-Total-Count`. Evidence is in `trigger_details`. |
| `GET /api/signals/{id}`, `PATCH /api/signals/{id}` | One signal; change its status. |
| `POST /api/signals/{id}/reanalyse` | Clear the brief so the next analysis writes a new one. |
| `GET /api/papers`, `GET /api/graph/{arxiv_id}` | Papers; citing and cited papers of one paper as nodes and links. |
| `GET /api/stats`, `GET /api/status` | Counts (1.x shape); full dashboard state. |
| `POST /api/jobs/{job}/run`, `GET /api/runs` | Queue a job; job history. |
| `POST /api/ingest`, `/api/detect`, `/api/digest` | 1.x triggers. They now queue jobs and answer 202 instead of running the work inside the request. |
| `GET/PUT /api/settings[/{group}]`, `POST /api/settings/{group}/test` | Settings. |

## Security

| Concern | Control |
|---|---|
| UI and API access | One password (`ADMIN_PASSWORD`), compared in constant time; sign-in rate-limited to 10 attempts per 15 minutes per IP. Sessions are signed, HttpOnly, SameSite=Strict cookies (Secure over HTTPS) that last 7 days and become invalid when the password changes. Scripts use the API token. |
| CSRF | Cookie-authenticated writes must send JSON and come from the app's own Origin. |
| Browser | Strict CSP (`script-src 'self'`, no inline code), `X-Frame-Options: DENY`, `no-referrer`, `nosniff`; API responses are `no-store`. The UI builds the DOM with text nodes only. |
| Secrets at rest | API keys and webhook URLs saved in the UI are encrypted with Fernet (key derived from `SECRET_KEY`). The API never returns them. |
| Network | Only `app` publishes a port, bound to 127.0.0.1. Postgres is reachable only on the compose network. Containers run as a non-root user. |
| Logs | Webhook URLs and keys are not logged. Healthchecks ping failures log the exception type only, because the URL holds the key. |

## Design decisions

| Decision | Instead of | Why |
|---|---|---|
| One Postgres with pgvector | Supabase, Neo4j AuraDB and Upstash Redis | One stateful service to run and back up, no free-tier pauses, and no in-memory fallbacks that returned demo data when a service was unreachable. The graph queries the detector needs are a join and a `GROUP BY`. |
| In-process scheduler (croniter) | supercronic with a crontab file | Schedules can be edited in the UI; runs show up in the same history as manual runs. |
| Small httpx LLM client | LangGraph and provider SDKs | One call per signal does not need a framework. Retries, fallback and timeouts are explicit; any OpenAI-compatible provider works. |
| Z-score drift test | River's ADWIN | ADWIN never reported drift on the 30-value series SignalZero keeps, so the 1.x vocabulary detector could not fire. |
| Settings in the database, validated by a schema | Environment variables | Changes take effect without a redeploy; the UI form, the API and validation come from one declaration (`settings/schema.py`). |
| Vanilla JS UI, no build step | A SPA framework | A few tables and forms; no Node toolchain; works under a strict CSP. |
| Jobs queued from the API | Work inside the request (`/api/detect` in 1.x) | The request returned before the work, which used a database session that had already closed. |
