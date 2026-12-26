# Local development helpers. Production runs in Docker (see compose.yaml).
.PHONY: install serve worker migrate run status test lint up down logs backup

install:
	uv sync

serve:
	uv run signalzero serve --reload

worker:
	uv run signalzero worker

migrate:
	uv run signalzero migrate

run:          ## make run JOB=pipeline
	uv run signalzero run $(JOB)

status:
	uv run signalzero status

test:         ## set TEST_DATABASE_URL to also run the integration tests
	uv run pytest -q

lint:
	uvx ruff check src/ tests/

up:
	./scripts/deploy.sh

down:
	docker compose down

logs:
	docker compose logs -f --tail 100

backup:
	./scripts/backup.sh
