# Operations

## Requirements

- Docker Engine with Compose v2.24 or later, on linux/amd64 or linux/arm64.
- About 1.5 GB of RAM. The embedding model and PyTorch take about 500 MB in the worker, and Postgres, the app and the worker need the rest. The first ingest downloads the model, about 90 MB, into the `hf-cache` volume.
- Outbound HTTPS to arXiv, Semantic Scholar, HackerNews (Algolia), your AI provider and your webhooks. Nothing needs to reach the server except your browser and your scripts, and those can come through Cloudflare Tunnel.

## Install

```bash
git clone https://github.com/vishnun0027/SignalZero.git ~/apps/signalzero && cd ~/apps/signalzero
cp .env.example .env
nano .env                     # set ADMIN_PASSWORD
./scripts/deploy.sh
```

`deploy.sh` creates `POSTGRES_PASSWORD` and `SECRET_KEY` in `.env` if they are missing, without printing them. It then builds the image, starts `db`, `app` and `worker`, and waits until both `/health` and the worker heartbeat report healthy. Migrations run when the app and the worker start.

Then open the UI and follow the steps in the [README](../README.md#quick-start).

### Exposing the UI

The app listens on `127.0.0.1:8088` only, the same port as 1.x. To use it from elsewhere, publish it over HTTPS:

- **Cloudflare Tunnel**: route a hostname to `http://localhost:8088`. Consider Cloudflare Access in front of everything except `/health`.
- **Reverse proxy** (Caddy, nginx): proxy to `127.0.0.1:8088` with TLS.

Session cookies are marked Secure when the request arrives over HTTPS (the `X-Forwarded-Proto` header or Cloudflare's `CF-Visitor` header).

### Continuous deployment

On every push to `main`, the CD job in `.github/workflows/ci-cd.yml` connects to the server over SSH as `SSH_USER`, updates `$HOME/apps/signalzero` and runs `deploy.sh`. If the `DOTENV_FILE` repository secret is set, its contents replace `.env` on every deploy. `deploy.sh` then carries over `POSTGRES_PASSWORD`, `SECRET_KEY`, `ADMIN_PASSWORD`, `API_TOKEN` and `LEGACY_DATABASE_URL` from the previous `.env` when the secret does not set them, so generated secrets survive. You can therefore set `ADMIN_PASSWORD` either in the `DOTENV_FILE` secret or once in `.env` on the server.

## Upgrading from SignalZero 1.x

Version 2 keeps everything in a bundled Postgres instead of Supabase, Neo4j AuraDB and Upstash Redis, and is configured in the UI. Your existing `.env` (or `DOTENV_FILE` secret) keeps working: API keys, models, the webhook, the arXiv query, detector thresholds and retention in it are used as defaults until you save other values in the UI.

1. Add `ADMIN_PASSWORD`, either to the `DOTENV_FILE` secret or to `.env` on the server.
2. Deploy: push to `main`, or run `git pull && ./scripts/deploy.sh` on the server. On the first deploy, `deploy.sh`:
   - copies the old Supabase `DATABASE_URL` to `LEGACY_DATABASE_URL` (compose points `DATABASE_URL` at the bundled database);
   - generates `POSTGRES_PASSWORD` and `SECRET_KEY`;
   - removes the old `signalzero-api` and `signalzero-scheduler` containers (`--remove-orphans`);
   - imports, reading only:
     - from Supabase: papers (with embeddings), signals (with their briefs and statuses) and cross-field baselines;
     - from Neo4j, if `NEO4J_URI` is set: every `CITES` edge, with its influence flag and context;
     - from Redis, if `REDIS_URL` is set: the vocabulary history (`vocab_freq:*`).
3. Open the UI and check the dashboard's Configuration panel.

Imported signals are marked as already alerted, so nothing is sent again. Imported signals older than 7 days without a brief are not sent to the LLM. arXiv version suffixes are dropped on import, which joins papers that 1.x stored as `2412.00001v1` with the citations that pointed at `2412.00001`.

If the import reports that the old database is unreachable over IPv6, use Supabase's **Session pooler** string (host `aws-0-<region>.pooler.supabase.com`, port 5432) as `LEGACY_DATABASE_URL`, then run:

```bash
docker compose up -d
docker compose exec app signalzero import-legacy
```

Until an import succeeds, every deploy tries it again. If Neo4j or Redis fails, the Supabase data is kept and the import reports which part failed; running it again completes it. The import can be repeated safely; it skips anything already copied.

Once you are satisfied, remove `LEGACY_DATABASE_URL`, `NEO4J_*` and `REDIS_URL` from `.env` (and the secret). You can then pause the Supabase project and delete the AuraDB and Upstash instances.

**What changed**

| 1.x | 2.x |
|---|---|
| Supabase, Neo4j AuraDB, Upstash Redis | One bundled Postgres with pgvector |
| `api` and `scheduler` (supercronic) containers | `db`, `app` and `worker` |
| `docker compose exec scheduler python scripts/main.py` | `docker compose exec app signalzero run pipeline`, or *Run pipeline now* |
| `scripts/weekly_digest.py` | `signalzero run digest` |
| `scripts/repair_signals.py` | Not needed: imported signals are cleaned up by the import, and new ones get a brief or stay without one |
| `scripts/check_sources.py`, `verify_connections.py` | *Test connection* buttons in Settings |
| `scripts/run_backtest.py` | Removed. It used the old in-memory demo stores. |
| `GET /api/health` | `GET /health`; `/api/health` still answers |
| `X-API-Key: $SIGNALZERO_API_KEY` | Still accepted; `Authorization: Bearer $API_TOKEN` also works |
| `POST /api/detect` etc. ran the work in the request | They queue a job and answer 202 |
| Settings in `.env`, redeploy to change | Settings in the UI, applied to the next job |

## Day-to-day

| Task | How |
|---|---|
| See what happened | Dashboard, Runs, or `docker compose logs -f worker` |
| Run a job now | Dashboard → *Run now*, or `docker compose exec app signalzero run pipeline` |
| Read the newest signals | Signals page, or `docker compose exec app signalzero signals` |
| Mark a signal as a false positive | Signals → open it → status |
| Get a new brief | Signals → open it → *Write a new brief* |
| Update | `git pull && ./scripts/deploy.sh` (or push to `main`) |
| Status from the shell | `docker compose exec app signalzero status` |

`signalzero run <job>` runs in the calling container and shares the same job lock as the worker. If a job is already running it exits with code 75 and does nothing.

## Backups

All state is in the `signalzero` schema of the `db` service. The `hf-cache` volume can always be downloaded again.

```bash
./scripts/backup.sh                     # writes backups/signalzero-YYYYMMDD-HHMMSS.dump, keeps the newest 14
KEEP=30 BACKUP_DIR=/mnt/backup ./scripts/backup.sh
```

Each dump is checked with `pg_restore --list` before it is kept. Schedule it with the host's cron:

```cron
30 3 * * * cd $HOME/apps/signalzero && ./scripts/backup.sh >> backups/backup.log 2>&1
```

Copy `backups/` off the machine, and keep a copy of `.env`: without the same `SECRET_KEY`, saved secrets cannot be decrypted. They would have to be entered again; everything else restores normally.

### Restore

```bash
./scripts/restore.sh backups/signalzero-20261226-033000.dump
```

It asks for confirmation. It then stops `app` and `worker`, replaces the `signalzero` schema with the dump, and starts them again.

## Monitoring

- `GET /health` returns 200 when the app and database are up, and 503 otherwise. Docker uses it as the app's health check.
- The worker writes a heartbeat every 15 seconds. `signalzero worker-health` (the worker's Docker health check) fails when it is older than 2 minutes. The dashboard shows the worker in red after 90 seconds.
- With a Healthchecks ping key set (Settings → Monitoring, or `HC_PING_KEY` in `.env` or `../healthchecks.env`), the scheduled pipeline pings `signalzero-daily` and the digest pings `signalzero-weekly-digest`, the same checks 1.x used.
- The dashboard lists configuration problems and AI usage over the last 24 hours.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Sign-in page says no password is configured | `ADMIN_PASSWORD` is unset. Add it to `.env`, then run `docker compose up -d`. |
| "Too many attempts" at sign-in | 10 failed attempts in 15 minutes from one IP. Wait, or restart `app`. |
| Worker shown red, jobs stay *queued* | The worker is down or stuck. Run `docker compose ps` and `docker compose logs worker`, then `docker compose restart worker`. |
| A setting shows *Unreadable* | It was encrypted with a different `SECRET_KEY`. Restore the old key, or enter the value again. |
| Ingest fails: "Semantic Scholar could not be read (HTTP 429)" | The shared public rate limit is exhausted. Papers are still stored and detected; their citations are fetched on a later run. Request a free API key from Semantic Scholar and set it in Settings → Sources. |
| Ingest fails: "arXiv returned no papers" | The query matches nothing, or arXiv is down. Use *Test connection* in Settings → Sources. |
| No cross-field signals | Citations take weeks to arrive. Leave *Older papers re-checked per run* (Settings → Sources) above 0 so older papers are checked again. |
| Signals have no brief | No AI provider is configured, or it fails: check the dashboard and *Test connection*. Signals wait for a provider; after three failed calls a signal is left without a brief. Use *Write a new brief* to try again. |
| No alerts | Only analysed signals that stay emerging or growing are alerted. Check Delivery (*Test connection* sends a test message) and the last *Write briefs* or pipeline run. |
| Import fails: "unreachable over IPv6" | Use the Supabase Session pooler URL; see [Upgrading](#upgrading-from-signalzero-1x). |
| App will not start: migration error | The log names the failed statement. Restore the last backup, or fix the database and redeploy. |

Logs never contain API keys or webhook URLs. Set `LOG_LEVEL=DEBUG` in `.env` and run `docker compose up -d` for more detail.
