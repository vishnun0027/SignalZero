import logging
import sys

from signalzero.core.agent.graph import analyze_signal_with_agent
from signalzero.core.detectors.convergent import run_convergent_discovery_detector
from signalzero.core.detectors.cross_field import run_cross_field_detector
from signalzero.core.detectors.hackernews import run_hn_detector
from signalzero.core.detectors.vocab_drift import run_vocab_emergence_detector
from signalzero.models.models import Signal
from signalzero.services.database import (
    InMemoryNeo4j,
    get_db,
    get_neo4j,
    init_postgres,
    require_configured_database,
)
from signalzero.services.ingestion import ingest_daily_papers
from signalzero.utils.config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("SignalZero.Main")

def run_pipeline() -> int:
    """Runs the daily pipeline. Returns the number of steps that failed."""
    failed = 0
    logger.info("Initializing Database Connections...")
    init_postgres()
    require_configured_database()
    db_generator = get_db()
    db = next(db_generator)

    try:
        logger.info("--- Step 1: Ingesting Daily Papers ---")
        try:
            ingest_daily_papers(db, limit=10) # Set to 10 for a fast first run
        except Exception as e:
            failed += 1
            db.rollback()
            logger.error(f"Ingestion failed, continuing with stored papers: {e}")

        logger.info("--- Step 2: Running Signal Detectors ---")
        logger.info("Running Vocab Drift Detector...")
        run_vocab_emergence_detector(db)

        logger.info("Running Cross Field Detector...")
        if isinstance(get_neo4j(), InMemoryNeo4j):
            # The in-memory stand-in returns demo papers, which must not become signals
            failed += 1
            logger.error("Neo4j is not reachable. Skipping the cross-field detector.")
        else:
            run_cross_field_detector(db)

        logger.info("Running Convergent Discovery Detector...")
        run_convergent_discovery_detector(db)

        logger.info("Running HackerNews Community Detector...")
        run_hn_detector(db)

        logger.info("--- Step 3: Triggering AI Agent on Emerging Signals ---")
        # Fetch signals that need analysis (status='emerging' but no brief generated yet)
        # Order by confidence desc and cap at settings.MAX_AGENT_ANALYSIS_PER_RUN
        unprocessed_signals = db.query(Signal).filter(
            Signal.status == "emerging",
            Signal.brief.is_(None)
        ).order_by(Signal.confidence.desc()).limit(settings.MAX_AGENT_ANALYSIS_PER_RUN).all()

        if not unprocessed_signals:
            logger.info("No new emerging signals require agent analysis.")
        else:
            logger.info(f"Found {len(unprocessed_signals)} emerging signals to analyze (capped at {settings.MAX_AGENT_ANALYSIS_PER_RUN}).")
            for signal in unprocessed_signals:
                try:
                    analyze_signal_with_agent(db, signal.id)
                except Exception as e:
                    failed += 1
                    logger.error(f"Failed to analyze signal {signal.id}: {e}")

        if failed:
            logger.error(f"--- Pipeline finished, but {failed} steps failed (see errors above) ---")
        else:
            logger.info("--- Pipeline Completed Successfully ---")
        return failed

    finally:
        db.close()

if __name__ == "__main__":
    sys.exit(1 if run_pipeline() else 0)
