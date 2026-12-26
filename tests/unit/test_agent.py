import datetime
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from signalzero.core.agent.graph import analyze_signal_with_agent, score_confidence_node
from signalzero.core.agent.llm import LLMError, call_llm
from signalzero.models.models import Paper, Signal
from signalzero.services.database import Base, InMemoryNeo4j, InMemoryRedis
from signalzero.utils.config import settings

TEST_DATABASE_URL = "sqlite:///:memory:"

@pytest.fixture(name="db_session")
def fixture_db_session(monkeypatch):
    engine = create_engine(TEST_DATABASE_URL, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSessionLocal()

    # Force mock DB state
    from signalzero.services import database
    database.redis_client = InMemoryRedis()
    database.neo4j_driver = InMemoryNeo4j()
    # The agent opens its own session
    monkeypatch.setattr(database, "SessionLocal", TestingSessionLocal)

    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)

def add_paper(db_session, arxiv_id="1706.03762"):
    db_session.add(Paper(
        arxiv_id=arxiv_id, title="Attention Is All You Need", summary="A transformer abstract.",
        published_date=datetime.date(2017, 6, 12), authors="A. Vaswani",
        primary_category="cs.CL", all_categories="cs.CL"
    ))
    db_session.commit()

def add_hn_signal(db_session):
    signal = Signal(type="hn_community", confidence=0.7, status="emerging", trigger_details=json.dumps(
        {"arxiv_id": "1706.03762", "hn_title": "Attention on HN", "points": 50, "comments": 9}))
    db_session.add(signal)
    db_session.commit()
    return signal

@patch("signalzero.core.agent.graph.call_llm", return_value="**Core Novelty:** attention")
def test_langgraph_agent_execution(mock_llm, db_session):
    """Verifies that the LangGraph research agent compiles, runs through all nodes,
    generates a brief, and commits the brief and updated status back to the database.
    """
    add_paper(db_session)
    # 1. Insert a mock Cross-Field citation signal
    trigger_details = {
        "arxiv_id": "1706.03762",
        "title": "Attention Is All You Need",
        "field_spread": 4,
        "citing_fields": ["cs.CL", "cs.CV", "cs.SD", "q-bio"],
        "total_citations": 45,
        "published_date": "2017-06-12"
    }

    signal = Signal(
        type="cross_field",
        confidence=0.8,
        trigger_details=json.dumps(trigger_details),
        status="emerging"
    )
    db_session.add(signal)
    db_session.commit()

    # Retrieve to get database generated ID
    signal_id = signal.id
    assert signal_id is not None

    # 2. Run agent analysis
    success = analyze_signal_with_agent(db_session, signal_id)
    assert success is True

    # 3. Verify modifications in DB
    refetched = db_session.query(Signal).filter(Signal.id == signal_id).first()
    assert refetched.brief is not None
    assert "Core Novelty" in refetched.brief
    assert refetched.status in ["growing", "emerging", "false_positive"]

@patch("signalzero.core.agent.graph.call_llm", return_value="brief")
def test_hn_signal_is_analyzed_with_the_paper(mock_llm, db_session):
    add_paper(db_session)
    analyze_signal_with_agent(db_session, add_hn_signal(db_session).id)
    prompt = mock_llm.call_args.args[1]
    assert "A transformer abstract." in prompt
    assert "Attention on HN" in prompt

@patch("signalzero.services.notifications.dispatch_notifications")
@pytest.mark.parametrize(("briefs", "expected"), [
    (["An incremental change.", "Still incremental."], 0.45),
    (["An incremental change.", "A useful method."], 0.6),
])
def test_reanalysis_scores_from_the_detector_confidence(mock_dispatch, db_session, briefs, expected):
    add_paper(db_session)
    signal = add_hn_signal(db_session)
    signal.confidence = 0.6
    db_session.commit()
    with patch("signalzero.core.agent.graph.call_llm", side_effect=briefs) as mock_llm:
        analyze_signal_with_agent(db_session, signal.id)
    assert mock_llm.call_count == 2
    assert signal.confidence == pytest.approx(expected)

@patch("signalzero.core.agent.graph.call_llm")
def test_missing_context_never_reaches_the_llm(mock_llm, db_session):
    signal = add_hn_signal(db_session)  # no paper stored
    with pytest.raises(ValueError, match="No context"):
        analyze_signal_with_agent(db_session, signal.id)
    mock_llm.assert_not_called()
    assert signal.brief is None

@patch("signalzero.services.notifications.dispatch_notifications")
def test_llm_failure_saves_and_sends_nothing(mock_dispatch, db_session):
    add_paper(db_session)
    signal = add_hn_signal(db_session)
    with pytest.raises(LLMError):  # no provider keys in tests
        analyze_signal_with_agent(db_session, signal.id)
    db_session.refresh(signal)
    assert signal.brief is None
    assert signal.status == "emerging"
    mock_dispatch.assert_not_called()

@pytest.mark.parametrize(("brief", "expected"), [
    ("Core Novelty: none, this is routine work.", 0.5),
    ("A breakthrough and a paradigm shift.", 0.5),
    ("An incremental change to a novel method.", 0.35),
])
def test_brief_wording_never_raises_confidence(brief, expected):
    state = {"signal_id": 1, "signal_type": "hn_community", "trigger_details": {}, "retrieved_context": "",
             "initial_confidence": 0.5, "confidence": 0.5, "brief": brief, "validation_status": "", "attempts": 0}
    assert score_confidence_node(state)["confidence"] == pytest.approx(expected)

def completion(text, finish_reason="stop"):
    message = SimpleNamespace(content=text)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)])

@pytest.mark.parametrize("first", [RuntimeError("model retired"), completion(""), completion("cut", "length")])
def test_llm_falls_back_to_nvidia(monkeypatch, first):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "g")
    monkeypatch.setattr(settings, "NVIDIA_API_KEY", "n")
    with patch("signalzero.core.agent.llm.OpenAI") as client:
        create: MagicMock = client.return_value.chat.completions.create
        create.side_effect = [first, completion("<think>hmm</think>real answer")]
        assert call_llm("s", "u") == "real answer"
    assert [c.kwargs["api_key"] for c in client.call_args_list] == ["g", "n"]
