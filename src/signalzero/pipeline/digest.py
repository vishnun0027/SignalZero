"""Weekly digest: the most confident analysed signals of the last 7 days."""

from typing import Any

from loguru import logger

from signalzero import db
from signalzero.pipeline import StageContext, StageError, notify


def select(limit: int) -> list[dict]:
    return db.fetch_all(
        """SELECT * FROM signalzero.signals
            WHERE created_at > now() - interval '7 days' AND status IN ('emerging', 'growing')
              AND brief IS NOT NULL
            ORDER BY confidence DESC, id LIMIT %s""", (limit,))


def run(ctx: StageContext) -> dict[str, Any]:
    delivery = ctx.cfg.delivery
    stats: dict[str, Any] = {"signals": 0, "sent": False}
    ctx.stats["digest"] = stats
    if not (delivery.slack_webhook_url or delivery.discord_webhook_url):
        stats["note"] = "no delivery channel configured"
        logger.warning("No Slack or Discord webhook configured; digest not sent")
        return stats
    chosen = select(delivery.digest_size)
    stats["signals"] = len(chosen)
    if not chosen:
        stats["note"] = "no analysed signals in the last 7 days"
        logger.info("No analysed signals in the last 7 days; digest not sent")
        return stats
    with notify.new_client() as client:
        accepted, errors = notify.send(client, delivery, notify.slack_digest(chosen), notify.discord_digest(chosen))
    stats["sent"] = accepted
    if errors:
        stats["errors"] = errors
    if not accepted:
        raise StageError("No channel accepted the digest: " + "; ".join(errors))
    return stats
