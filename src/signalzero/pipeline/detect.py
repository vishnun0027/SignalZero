"""Detect stage: runs every detector; one failing detector does not stop the others."""

from typing import Any

from loguru import logger

from signalzero.detectors import convergent, cross_field, hackernews, vocab_drift
from signalzero.pipeline import StageContext, StageError


def run(ctx: StageContext) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    ctx.stats["detect"] = stats
    detectors = (
        ("vocab_drift", lambda: vocab_drift.run(ctx.cfg)),
        ("cross_field", lambda: cross_field.run(ctx.cfg)),
        ("convergent", lambda: convergent.run(ctx.cfg)),
        ("hn_community", lambda: hackernews.run(ctx.cfg, stop=ctx.stop)),
    )
    errors = []
    for name, detector in detectors:
        if ctx.stopping():
            break
        try:
            stats[name] = detector()
            logger.info(f"Detector {name}: {stats[name]}")
        except Exception as e:  # noqa: BLE001 - report it and run the other detectors
            logger.exception(f"Detector {name} failed")
            stats[name] = {"error": f"{type(e).__name__}: {e}"}
            errors.append(f"{name}: {e}")
    stats["new_signals"] = sum(s.get("signals", 0) for s in stats.values() if isinstance(s, dict))
    if errors:
        raise StageError("; ".join(errors))
    return stats
