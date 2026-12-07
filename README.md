# SignalZero

*Weak Signal Intelligence for Emerging Technologies*

## The Vision

SignalZero is built on a single, powerful premise: **to detect emerging technologies 3–6 months before they enter mainstream discourse.** 

We are building a "scientific telescope" pointed at the frontier of human knowledge, designed to detect faint light from ideas that have not yet arrived. SignalZero monitors what has *not yet trended* — sparse, early-stage signals that historically precede major breakthroughs.

## The Objective

Every organization that builds on emerging technology faces the same problem: by the time a breakthrough is visible on mainstream channels (news, tech blogs, social media), it is already 12–18 months old. The decision window — when early adopters gain a structural advantage — has already closed.

Current tools like search trends or news aggregators only measure what is already known. SignalZero aims to close this intelligence gap. By automatically monitoring scientific literature and technical communities, it algorithmically extracts early indicators of paradigm shifts and generates structured executive briefings. 

## How It Works: The "Weak Signal" Phenomenon

A weak signal is an early, faint, and ambiguous indicator of a future development. SignalZero looks for three specific patterns that historically precede major technological breakthroughs:

1. **Cross-Field Anomaly:** When an idea originates in one specific field but is quickly adopted by researchers in entirely different domains. This indicates a general-purpose mechanism solving broad problems.
2. **Vocabulary Emergence:** When a completely new technical term appears with near-zero frequency, then accelerates in usage over a short period.
3. **Convergent Discovery:** When multiple independent research groups publish work on the exact same novel concept simultaneously, indicating the idea has reached its natural threshold of discovery.

## Why This Matters

SignalZero is not a productivity tool or a chat interface. It is a scientific instrument designed to find the next big thing while it is still just a handful of papers and a new idea. The most important outcome is gaining a deep understanding of how scientific knowledge propagates, how ideas cross boundaries, and how breakthroughs look in their earliest, most fragile moments — before the world even has words for them.

---

## 🚀 Production Deployment

In production SignalZero runs as a Docker Compose stack ([compose.yaml](compose.yaml)) on an OCI ARM64 VM (`~/apps/signalzero`):
- **`api`**: FastAPI, published on `127.0.0.1:8088` only. Every endpoint except `/api/health` needs an `X-API-Key` header matching `SIGNALZERO_API_KEY`; without that setting the API is locked.
- **`scheduler`**: [supercronic](https://github.com/aptible/supercronic) running the jobs in [config/cron/crontab](config/cron/crontab) (UTC): the daily pipeline at 08:00 and the weekly digest on Friday at 17:00.

Postgres (Supabase), Neo4j (AuraDB) and Redis (Upstash) are external and configured in `.env` on the server (never committed; see `.env.example`). The sentence-transformers model is cached on the `hf-cache` volume.

### Automated CI/CD
[.github/workflows/ci-cd.yml](.github/workflows/ci-cd.yml) runs lint and tests on every push and PR. On pushes to `main` it connects to the VM over SSH as `SSH_USER`, updates `~/apps/signalzero` and runs the deploy script. If the `DOTENV_FILE` secret is set, its contents replace the server's `.env`.

### Deployment script
[scripts/deploy.sh](scripts/deploy.sh) builds the image, recreates the stack and health-checks `http://127.0.0.1:8088/api/health`. Schema migrations run automatically when the API starts.

```bash
./scripts/deploy.sh
docker compose ps
docker compose logs -f api scheduler
docker compose exec scheduler python scripts/main.py   # run the pipeline now
```
