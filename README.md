# SignalZero

[![CI/CD Pipeline](https://github.com/vishnun0027/SignalZero/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/vishnun0027/SignalZero/actions/workflows/ci-cd.yml)

*Weak signal intelligence for emerging technologies.*

SignalZero watches new research papers for early signs that an idea is about to matter: papers cited from unexpected fields, technical terms that suddenly appear, several independent groups landing on the same idea, and papers that start a discussion on HackerNews. For each signal it writes a short brief with an LLM and sends an alert to Slack or Discord, plus a weekly digest of the strongest signals.

It is built for one person on one small server, and is configured from a web UI.

## How it works

```
arXiv ──> ingest ──> detect ──> analyse ──> alerts and weekly digest ──> Slack / Discord
            │           │           │
  Semantic Scholar      └── Postgres + pgvector ──┘
```

1. **Ingest** reads new papers from arXiv, embeds each abstract locally (all-MiniLM-L6-v2), and fetches citation counts, references and citations (with their context and influence) from Semantic Scholar. A few older papers are re-checked every run, because citations arrive weeks after publication.
2. **Detect** runs four detectors:
   - **Cross-field**: a paper cited from several distinct fields, scored against what is normal for its own field.
   - **Vocabulary drift**: a term whose frequency jumps well above its recent history.
   - **Convergent research**: three or more papers from different authors with very similar abstracts, unlike older work.
   - **HackerNews traction**: a recent paper discussed on HackerNews.
3. **Analyse** asks the LLM for a brief and an assessment (breakthrough, notable or incremental), adjusts the confidence, and alerts on signals that remain strong.
4. **Digest** sends the top signals of the week every Friday.

Every signal keeps its evidence, so the UI shows why it was raised.

## Quick start

Requirements: Docker with Compose, and an API key for any OpenAI-compatible LLM (Groq, NVIDIA, OpenAI, OpenRouter, or a local Ollama).

```bash
git clone https://github.com/vishnun0027/SignalZero.git && cd SignalZero
cp .env.example .env
# set ADMIN_PASSWORD in .env (deploy.sh generates the database password and secret key)
./scripts/deploy.sh
```

Open http://127.0.0.1:8088, sign in, then:

1. **Settings → AI provider (primary)**: paste an API key and press *Test connection*.
2. **Settings → Sources**: check the arXiv query; add a Semantic Scholar API key if you have one.
3. **Settings → Delivery**: add a Slack or Discord webhook and send a test message.
4. **Dashboard → Run pipeline now**.

To reach the UI from elsewhere, put Cloudflare Tunnel or a reverse proxy with HTTPS in front of port 8088.

## Documentation

- [Architecture](docs/architecture.md): components, data model, detectors and design decisions.
- [Configuration](docs/configuration.md): every setting, environment variables, and how values are resolved.
- [Operations](docs/operations.md): deployment, upgrading from 1.x, backups, monitoring and troubleshooting.
- [Execution plan](EXECUTION_PLAN.md): the review behind version 2 and the problems it fixed.
- [Project proposal](docs/SignalZero_Project_Proposal.md): the original idea.
