# SignalZero

[![CI/CD Pipeline](https://github.com/vishnun0027/SignalZero/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/vishnun0027/SignalZero/actions/workflows/ci-cd.yml)

SignalZero looks for early signs of emerging AI/ML research. Each day it ingests new arXiv papers, runs four detectors over text, embeddings, citations and community activity, and writes a short brief for the strongest signals.

The goal is to surface ideas 3-6 months before mainstream coverage. That lead time is a target and has not been measured yet; see [Evaluation status](#evaluation-status).

## How it works

```mermaid
flowchart LR
    A[arXiv] --> I[Ingestion]
    S[Semantic Scholar] --> I
    I --> P[(Postgres: papers, embeddings, signals)]
    I --> N[(Neo4j: citation graph)]
    P --> D[Detectors]
    N --> D
    R[(Redis: term history, caches)] <--> D
    H[HackerNews search] --> D
    D --> G[LangGraph analysis]
    G --> P
    G --> O[Notifications]
    P --> F[FastAPI]
```

| Detector | What it looks for | Method |
| --- | --- | --- |
| Cross-field | Papers cited from several distinct fields | Field spread against a per-field baseline, weighted by influential citations and citation intent |
| Vocabulary drift | Technical terms whose usage accelerates | ADWIN drift detection on daily term frequency, with a z-score fallback |
| Convergent discovery | Independent groups publishing similar work | Embedding similarity clusters with no shared author surnames |
| Community | Recent papers gaining traction on HackerNews | Points and comments on posts that link to the paper |

The LangGraph step retrieves the source papers, generates a brief, lowers confidence when the brief calls the work incremental, and decides whether to publish. It rejects a signal that has no source context, so the LLM is never asked to write a brief from nothing.

The design of the cross-field detector is described in [Cross-field inflation hardening](docs/cross_field_inflation_hardening.md).

## Quick start

Run the tests, which mock all external services. Requires [uv](https://docs.astral.sh/uv/) and Python 3.12.

```bash
git clone https://github.com/vishnun0027/SignalZero.git && cd SignalZero
uv sync
DATABASE_URL="sqlite:///./test.db" GROQ_API_KEY="dummy" uv run pytest tests/unit/
```

To run the full pipeline you need Postgres, Neo4j, Redis and an API key for Groq, NVIDIA or OpenAI:

```bash
cp .env.example .env   # fill in the credentials
uv run python scripts/verify_connections.py
uv run python scripts/main.py
```

Detector thresholds and the arXiv query are set in `.env`; every option is listed in [.env.example](.env.example).

## API

All endpoints except `/api/health` need an `X-API-Key` header matching `SIGNALZERO_API_KEY`.

| Method | Path |
| --- | --- |
| GET | `/api/health` |
| GET | `/api/signals`, `/api/signals/{signal_id}` |
| GET | `/api/graph/{arxiv_id}` |
| GET | `/api/stats` |
| POST | `/api/ingest`, `/api/detect`, `/api/digest` |

## Evaluation status

Detection quality has not been validated on historical data.

`scripts/run_backtest.py` is a simulation that checks the detectors run end to end. It uses mocked citation, drift and HackerNews data, hand-made embeddings, and lead times written into the script. Its precision and recall output must not be read as real performance.

A real evaluation needs to:

1. Replay papers in date order, so detectors see only what existed at the time.
2. Fix a list of breakthroughs and ordinary papers before running.
3. Report precision at k, recall and median lead time against a simple citation-count baseline.

## Limitations

- The daily run ingests a small batch of papers, which limits vocabulary statistics.
- Citation signals lag publication, so the cross-field detector is slower than the others.
- Author independence is checked by surname, so common surnames can hide real convergence.
- Confidence scores are heuristic and are not calibrated probabilities.

## Deployment

Production runs as a Docker Compose stack ([compose.yaml](compose.yaml)): `api` (FastAPI on `127.0.0.1:8088`) and `scheduler` ([supercronic](https://github.com/aptible/supercronic), jobs in [config/cron/crontab](config/cron/crontab)). The pipeline runs daily at 08:00 UTC and the digest on Friday at 17:00 UTC.

```bash
./scripts/deploy.sh
docker compose logs -f api scheduler
```

[CI/CD](.github/workflows/ci-cd.yml) runs lint and tests on every pull request. A push to `main` that passes is deployed to the server over SSH.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), [CODING_STANDARDS.md](CODING_STANDARDS.md) and [SECURITY.md](SECURITY.md). Licensed under the terms in [LICENSE](LICENSE).
