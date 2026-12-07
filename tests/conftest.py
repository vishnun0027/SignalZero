import pytest

from signalzero.utils.config import settings


@pytest.fixture(autouse=True)
def no_external_services(monkeypatch):
    """A local .env holds real credentials: tests must never post alerts, call an LLM
    or open the configured database."""
    for name in (
        "DISCORD_WEBHOOK_URL",
        "SLACK_WEBHOOK_URL",
        "GROQ_API_KEY",
        "NVIDIA_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.setattr(settings, name, "")

    def blocked(*args, **kwargs):
        raise RuntimeError("Tests must not open the configured database")

    monkeypatch.setattr("signalzero.services.database.init_postgres", blocked)
    monkeypatch.setattr("signalzero.services.database.SessionLocal", None)
