"""One-off repair of signals stored before the HackerNews matching and LLM fixes.

- HackerNews signals whose post does not link to the paper become false positives.
- All other signals get a new brief written from the stored papers.

Confidence is left alone and no notifications are sent. Dry run by default:

    python scripts/repair_signals.py                        # show what would change
    python scripts/repair_signals.py --apply --backup b.json
"""
import argparse
import json
import time
from pathlib import Path

import requests

from signalzero.core.agent.graph import analyze_impact_node, retrieve_context_node
from signalzero.core.detectors.hackernews import links_to_paper
from signalzero.models.models import Signal
from signalzero.services.database import get_db_session

# The fixes went live after this signal id
LAST_AFFECTED_ID = 57
REJECTED = "Rejected: the linked HackerNews post is not about this paper."


def is_wrong_match(details: dict) -> bool:
    story_id = details["hn_url"].split("id=")[-1]
    res = requests.get(f"https://hacker-news.firebaseio.com/v0/item/{story_id}.json", timeout=15)
    res.raise_for_status()
    story = res.json()
    if not story:
        raise ValueError(f"HackerNews story {story_id} not found")
    return not links_to_paper(story.get("url"), details["arxiv_id"])


def new_brief(signal: Signal, details: dict) -> str:
    state = {"signal_id": signal.id, "signal_type": signal.type, "trigger_details": details}
    state |= retrieve_context_node(state)  # type: ignore[arg-type]
    return analyze_impact_node(state)["brief"]  # type: ignore[arg-type]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="save the changes")
    parser.add_argument("--backup", type=Path, help="file for the old values (required with --apply)")
    args = parser.parse_args()
    if args.apply and (not args.backup or args.backup.exists()):
        parser.error("--apply needs --backup with a file that does not exist yet")

    db = get_db_session()
    signals = db.query(Signal).filter(Signal.id <= LAST_AFFECTED_ID).order_by(Signal.id).all()
    if args.apply:
        old = [{"id": s.id, "status": s.status, "brief": s.brief} for s in signals]
        args.backup.write_text(json.dumps(old, indent=1))

    counts = {"rejected": 0, "rewritten": 0, "failed": 0}
    for signal in signals:
        details = json.loads(signal.trigger_details)
        try:
            if signal.type == "hn_community" and is_wrong_match(details):
                signal.status, signal.brief = "false_positive", REJECTED
                result = "rejected"
            else:
                signal.brief = new_brief(signal, details)
                result = "rewritten"
                time.sleep(5)  # stay below the LLM rate limit
            if args.apply:
                db.commit()
            else:
                print(f"\n#{signal.id} {result}: {details.get('paper_title', signal.type)}\n{signal.brief}")
                db.rollback()
        except Exception as e:
            db.rollback()
            result = "failed"
            print(f"#{signal.id} failed, left unchanged: {e}")
        counts[result] += 1
    db.close()
    print(f"\n{'Applied' if args.apply else 'Dry run, nothing saved'}: {counts}")


if __name__ == "__main__":
    main()
