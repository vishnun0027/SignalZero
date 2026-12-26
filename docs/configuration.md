# Configuration

SignalZero has two kinds of configuration:

- **Environment variables** (`.env`): only what is needed before the database can be read. That is the database location, the secret key and the admin password, plus the 1.x sources read once by the import.
- **Settings** (web UI → Settings): everything else. They are stored in the database, validated on save, and used by the next job without a restart.

## Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `POSTGRES_PASSWORD` | yes (Docker) | Password of the bundled Postgres. `deploy.sh` generates one if missing. |
| `SECRET_KEY` | yes | Encrypts secrets saved in the UI and signs sessions. `deploy.sh` generates one if missing. **Keep it stable**: if it changes, saved secrets have to be entered again. |
| `ADMIN_PASSWORD` | yes | Password for the web UI. Sign-in is refused while it is unset. Changing it signs out every session. |
| `API_TOKEN` | no | Token for scripts calling the API, sent as `Authorization: Bearer <token>` or `X-API-Key: <token>`. |
| `SIGNALZERO_API_KEY` | no | The 1.x API key. Accepted in place of `API_TOKEN` when that is unset, so existing clients keep working. |
| `DATABASE_URL` | outside Docker | Postgres connection string. Inside Docker, compose sets it to the bundled database. |
| `PGPASSWORD` | outside Docker | Database password, if it is not in `DATABASE_URL`. Inside Docker, compose sets it from `POSTGRES_PASSWORD`. |
| `LOG_LEVEL`, `LOG_FORMAT` | no | `INFO` by default; `LOG_FORMAT=json` for structured logs. |
| `DEBUG` | no | `true` serves the interactive API docs at `/api/docs`. Leave off in production. |
| `DB_POOL_SIZE` | no | Connections per process (default 8). |
| `LEGACY_DATABASE_URL` | upgrade only | The 1.x Supabase database, read once by `signalzero import-legacy`. `deploy.sh` copies the old `DATABASE_URL` here. |
| `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD` | upgrade only | The 1.x citation graph, read once by the import. |
| `REDIS_URL` | upgrade only | The 1.x Redis, whose vocabulary history is read once by the import. |

Generate secrets with `openssl rand -hex 32`. On a server, keep `.env` at mode 600 (`deploy.sh` sets this).

## How a setting's value is chosen

For each setting, the first of these that exists wins:

1. A value saved in the UI (badge **Saved here**).
2. An environment variable from the tables below (badge **From .env**). This keeps a 1.x `.env` working with no changes.
3. The built-in default (badge **Default**).

*Reset to default* (or *Use .env or default* for secrets) deletes the saved value, so the next source applies.

Secrets are encrypted before they are stored. The UI and API never return them: they show only whether a value is set and its last four characters. To change one, type a new value. To remove it, tick *Remove the saved value*.

Groups with a *Test connection* button test the values in the form, saved or not.

## Settings reference

### AI provider (primary) (`llm_primary`)
Tried first for every brief.

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| Use this provider | `True` |  |  |
| API base URL | `https://api.groq.com/openai/v1` |  | Any OpenAI-compatible endpoint, for example https://api.groq.com/openai/v1, https://integrate.api.nvidia.com/v1, https://api.openai.com/v1 or http://host.docker.internal:11434/v1 for a local Ollama. |
| API key | (secret) | `GROQ_API_KEY` | Leave empty to skip this provider. For keyless local servers such as Ollama, enter any placeholder value. |
| Model | `openai/gpt-oss-120b` | `GROQ_MODEL` | Writes the brief for each signal. Reasoning models work; their thinking is removed. |

### AI provider (fallback) (`llm_fallback`)
Used when the primary provider is not set up or fails.

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| Use this provider | `True` |  |  |
| API base URL | `https://integrate.api.nvidia.com/v1` |  | Any OpenAI-compatible endpoint, for example https://api.groq.com/openai/v1, https://integrate.api.nvidia.com/v1, https://api.openai.com/v1 or http://host.docker.internal:11434/v1 for a local Ollama. |
| API key | (secret) | `NVIDIA_API_KEY` | Leave empty to skip this provider. For keyless local servers such as Ollama, enter any placeholder value. |
| Model | `nvidia/nemotron-3.5-super-vl-120b-a12b` | `NVIDIA_MODEL` | Writes the brief for each signal. Reasoning models work; their thinking is removed. |

### AI provider (last resort) (`llm_backup`)
Used when both other providers fail.

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| Use this provider | `True` |  |  |
| API base URL | `https://api.openai.com/v1` |  | Any OpenAI-compatible endpoint, for example https://api.groq.com/openai/v1, https://integrate.api.nvidia.com/v1, https://api.openai.com/v1 or http://host.docker.internal:11434/v1 for a local Ollama. |
| API key | (secret) | `OPENAI_API_KEY` | Leave empty to skip this provider. For keyless local servers such as Ollama, enter any placeholder value. |
| Model | `gpt-4o-mini` | `OPENAI_MODEL` | Writes the brief for each signal. Reasoning models work; their thinking is removed. |

### Delivery (`delivery`)
Where alerts and the weekly digest are sent. Set at least one channel.

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| Slack incoming webhook | (secret) | `SLACK_WEBHOOK_URL` | Anyone with this URL can post to the channel, so it is stored encrypted. |
| Discord webhook | (secret) | `DISCORD_WEBHOOK_URL` |  |
| Send an alert for each new signal | `True` |  | Sent after the AI has written the brief, for emerging and growing signals only. |
| Signals per weekly digest | `5` |  |  Range 1 to 20. |

### Sources (`sources`)
What is read on each pipeline run.

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| arXiv query | `cat:cs.AI OR cat:cs.LG OR cat:cs.CL OR cat:cs.CV OR cat:cs.NE OR cat:cs.MA OR cat:cs.RO OR cat:cs.CR OR cat:cs.CY` | `ARXIV_QUERY` | arXiv API search syntax. The newest matching papers are read first. For all of computer science add categories such as cat:cs.SE OR cat:cs.DC. |
| Papers read per run | `10` |  | Each new paper costs one Semantic Scholar request, about 3 seconds without an API key. Range 1 to 500. |
| Older papers re-checked per run | `20` |  | Citations arrive weeks after publication, so stored papers are asked for new citations again, oldest check first, at most every 14 days. Each costs two Semantic Scholar requests. Range 0 to 500. |
| Semantic Scholar API key | (secret) | `SEMANTIC_SCHOLAR_API_KEY` | Optional. Without a key requests are slowed to stay under the public rate limit. |
| Look for papers discussed on HackerNews | `True` |  |  |

### Detection (`detection`)
Thresholds of the four detectors and the analysis budget.

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| Cross-field: minimum citing fields | `3` | `CROSS_FIELD_MIN_FIELDS` | A paper is a candidate when papers from at least this many fields cite it. Range 2 to 20. |
| Vocabulary: minimum mentions | `2` | `VOCAB_DRIFT_MIN_COUNT` | A term must appear this often in recent abstracts to be tracked. Range 1 to 100. |
| Convergent: minimum papers | `3` | `CONVERGENT_MIN_CLUSTER_SIZE` | Independent groups needed for a convergent discovery. Range 2 to 50. |
| Convergent: look back (days) | `90` | `CONVERGENT_LOOKBACK_DAYS` |  Range 7 to 365. |
| Convergent: similarity (0.5 to 1) | `0.78` | `CONVERGENT_SIMILARITY_THRESHOLD` | Abstracts at least this similar count as the same idea. Range 0.5 to 1. |
| Signals analysed per run | `5` | `MAX_AGENT_ANALYSIS_PER_RUN` | Each costs one AI call. The highest-confidence signals go first; the rest wait. Range 1 to 100. |

### Schedule (`schedule`)
When jobs run, as cron expressions (minute hour day month weekday).

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| Time zone | `UTC` | `SIGNALZERO_TIMEZONE` | IANA name such as Europe/Berlin or Asia/Kolkata. |
| Run the daily pipeline | `True` |  |  |
| Pipeline schedule | `0 8 * * *` |  | Reads new papers, runs the detectors and writes briefs. |
| Send the weekly digest | `True` |  |  |
| Digest schedule | `0 17 * * 5` |  |  |
| Delete old data | `True` |  |  |
| Clean-up schedule | `0 1 * * 0` |  |  |

### Retention (`retention`)
How long papers, citations and history are kept.

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| Keep papers for (days) | `365` | `DATA_RETENTION_DAYS` | Older papers, their citations, term history, job runs and AI call logs are deleted by the clean-up job. Signals are kept. Range 30 to 3650. |

### Monitoring (`monitoring`)
Report scheduled job results to Healthchecks.io.

| Setting | Default | Environment variable | Notes |
|---|---|---|---|
| Healthchecks ping key | (secret) | `HC_PING_KEY` | The pipeline reports to the check signalzero-daily, the digest to signalzero-weekly-digest. |
| Healthchecks ping URL | `https://hc-ping.com` | `HC_PING_URL` |  |

## What 1.x settings became

| 1.x variable | Now |
|---|---|
| `GROQ_API_KEY`, `NVIDIA_API_KEY`, `OPENAI_API_KEY`, `*_MODEL` | AI provider settings; still read from `.env` as defaults. |
| `SLACK_WEBHOOK_URL`, `DISCORD_WEBHOOK_URL` | Delivery settings. |
| `ARXIV_QUERY`, `SEMANTIC_SCHOLAR_API_KEY` | Sources settings. |
| `CROSS_FIELD_MIN_FIELDS`, `VOCAB_DRIFT_MIN_COUNT`, `CONVERGENT_*`, `MAX_AGENT_ANALYSIS_PER_RUN` | Detection settings. |
| `DATA_RETENTION_DAYS` | Retention setting. |
| `HC_PING_KEY`, `HC_PING_URL` | Monitoring settings. |
| `SIGNALZERO_API_KEY` | Still accepted as the API token. |
| `DATABASE_URL` (Supabase) | Moved to `LEGACY_DATABASE_URL` for the one-time import; compose points `DATABASE_URL` at the bundled database. |
| `NEO4J_*`, `REDIS_URL` | Read once by the import; no longer used at runtime. |
| `CROSS_FIELD_*_WEIGHT`, `CROSS_FIELD_ZSCORE_*`, `BASELINE_WINDOW_*` | Removed. 1.x declared them but never read them. |
| `JWT_SECRET_KEY`, `ENV`, `HOST`, `PORT` | Removed. Nothing used them. |
| crontab (`0 8 * * *`, `0 17 * * 5`) | Schedule settings, same defaults, editable in the UI. |
