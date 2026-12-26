# Contributing to SignalZero

First off, thank you for considering contributing to SignalZero! It's people like you that make open source such a great community.

## Where do I go from here?

If you've noticed a bug or have a feature request, make one! It's generally best if you get confirmation of your bug or approval for your feature request this way before starting to code.

## Fork & create a branch

If this is something you think you can fix, then fork SignalZero and create a branch with a descriptive name.

## Get the test suite running

Install the dependencies with `uv` and run the linter and tests:

```bash
uv sync
uvx ruff check src/ tests/
uv run pytest
```

Unit tests need nothing external. Integration tests need a disposable Postgres with pgvector, and are skipped unless `TEST_DATABASE_URL` points at one:

```bash
docker run -d --name sz-test -e POSTGRES_PASSWORD=postgres -p 5433:5432 pgvector/pgvector:pg17
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5433/postgres uv run pytest
```

The tests drop and recreate the `signalzero` schema in that database. See [docs/coding_standards.md](docs/coding_standards.md) for conventions.

## Implement your fix or feature

At this point, you're ready to make your changes. Feel free to ask for help; everyone is a beginner at first.

## Make a Pull Request

At this point, you should switch back to your master branch and make sure it's up to date with SignalZero's master branch.
Then create a Pull Request with a clear description of the changes you've made.
