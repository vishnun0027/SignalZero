"""Analyse stage: an LLM brief for the newest signals, then alerts.

Replaces the 1.x LangGraph agent, whose four nodes ran in a straight line. Two of
its behaviours are fixed here: confidence went up whenever the brief contained
"novel", which its own prompt heading "Core Novelty" guaranteed, and low scores
re-ran the identical prompt. The model now states its assessment explicitly.
"""

from typing import Any

from loguru import logger

from signalzero import db
from signalzero.llm import LLMError
from signalzero.pipeline import StageContext, StageError, notify
from signalzero.settings.store import llm_ready
from signalzero.signals import TYPE_LABELS

MAX_ATTEMPTS = 3
ALERT_WINDOW_DAYS = 7
ASSESSMENTS = {"breakthrough": 0.10, "notable": 0.0, "incremental": -0.15}

SYSTEM_PROMPT = """You are the SignalZero research agent, an analyst of scientometrics and emerging technology.
You read a weak-signal indicator from the scientific literature and write a concise, professional and
actionable "Why this matters" brief.

Use only facts from the context. Do not invent results, adopters or numbers.
Write the brief in Markdown with these four bold headings, under 250 words in total:
**Core novelty:** the new technical idea.
**Why it matters:** which other fields could benefit, and why.
**Potential applications:**
**Watch list:** what to look for in the next 90 days.

Then judge the signal: "breakthrough" if it could shift a field, "incremental" if it is a minor or
marginal improvement, otherwise "notable".

Reply with one JSON object and nothing else:
{"brief": "<the brief in Markdown>", "assessment": "breakthrough" | "notable" | "incremental"}"""


def _paper(c: Any, arxiv_id: str | None) -> dict | None:
    if not arxiv_id:
        return None
    return c.execute("SELECT arxiv_id, title, abstract, authors FROM signalzero.papers WHERE arxiv_id = %s",
                     (arxiv_id,)).fetchone()


def build_context(signal: dict) -> str:
    """Source material for the brief. Empty when the papers are no longer stored."""
    d = signal["details"]
    t = signal["type"]
    parts: list[str] = []
    with db.conn() as c:
        if t == "cross_field":
            p = _paper(c, d.get("arxiv_id"))
            if p:
                parts += [f"Primary paper: {p['title']} (arXiv {p['arxiv_id']})", f"Abstract: {p['abstract']}",
                          f"Citing fields: {notify._citing_fields(d)}",
                          f"Total citations: {d.get('total_citations', 0)}, "
                          f"influential: {d.get('influential_count', 0)}"]
        elif t == "vocab_drift":
            term = d.get("term", "")
            rows = c.execute(
                "SELECT title, abstract FROM signalzero.papers WHERE abstract ILIKE %(p)s OR title ILIKE %(p)s "
                "ORDER BY published_date DESC LIMIT 3", {"p": f"%{term}%"}).fetchall()
            if rows:
                parts += [f"Emerging technical term: '{term}'",
                          f"Current frequency: {float(d.get('current_rel_freq', 0)):.4f} per 10,000 words",
                          f"Previous mean: {float(d.get('mean_prior', 0)):.4f}",
                          "Recent papers using the term:"]
                parts += [f"- {r['title']} (abstract: {r['abstract'][:300]}...)" for r in rows]
        elif t == "convergent":
            papers = [p for p in (_paper(c, x.get("arxiv_id")) for x in d.get("papers") or []) if p]
            if papers:
                parts.append("Papers from independent groups exploring a similar idea:")
                for p in papers:
                    parts += [f"- {p['title']} (by {', '.join(p['authors'])})", f"  Abstract: {p['abstract']}"]
        elif t == "hn_community":
            p = _paper(c, d.get("arxiv_id"))
            if p:
                parts += [f"Paper discussed on HackerNews: {p['title']} (arXiv {p['arxiv_id']})",
                          f"Abstract: {p['abstract']}", f"HackerNews post: {d.get('hn_title')}",
                          f"Points: {d.get('points', 0)}, comments: {d.get('comments', 0)}"]
    return "\n".join(parts)


def judge(confidence: float, assessment: str) -> tuple[float, str]:
    """New confidence and status after the model's assessment."""
    confidence = min(0.99, max(0.1, confidence + ASSESSMENTS.get(assessment, 0.0)))
    status = "growing" if confidence >= 0.8 else "emerging" if confidence >= 0.55 else "false_positive"
    return round(confidence, 4), status


def analyse_one(llm: Any, signal: dict) -> dict:
    """Writes the brief for one signal and stores it. Raises LLMError or ValueError."""
    context = build_context(signal)
    if not context:
        # Without source material the model would invent the brief.
        raise ValueError("No source material: the papers of this signal are no longer stored.")
    reply = llm.chat_json(
        [{"role": "system", "content": SYSTEM_PROMPT},
         {"role": "user", "content": f"Signal type: {TYPE_LABELS[signal['type']]}\n\nContext:\n{context}"}],
        purpose="brief")
    brief = str(reply.get("brief") or "").strip()
    assessment = str(reply.get("assessment") or "").strip().lower()
    if not brief:
        raise LLMError("The reply had no brief")
    if assessment not in ASSESSMENTS:
        assessment = "notable"
    confidence, status = judge(float(signal["confidence"]), assessment)
    return db.fetch_one(
        """UPDATE signalzero.signals SET brief = %s, assessment = %s, confidence = %s, status = %s,
                  analysed_at = now(), attempts = attempts + 1, last_error = NULL
            WHERE id = %s RETURNING *""",
        (brief, assessment, confidence, status, signal["id"]),
    )


def queue(limit: int) -> list[dict]:
    return db.fetch_all(
        """SELECT * FROM signalzero.signals WHERE status = 'emerging' AND brief IS NULL AND attempts < %s
            ORDER BY confidence DESC, id LIMIT %s""", (MAX_ATTEMPTS, limit))


def pending_alerts() -> list[dict]:
    return db.fetch_all(
        """SELECT * FROM signalzero.signals
            WHERE brief IS NOT NULL AND notified_at IS NULL AND status IN ('emerging', 'growing')
              AND analysed_at > now() - make_interval(days => %s)
            ORDER BY analysed_at, id""", (ALERT_WINDOW_DAYS,))


def send_alerts(ctx: StageContext, stats: dict) -> list[str]:
    delivery = ctx.cfg.delivery
    if not delivery.alerts_enabled or not (delivery.slack_webhook_url or delivery.discord_webhook_url):
        return []
    errors: list[str] = []
    with notify.new_client() as client:
        for s in pending_alerts():
            if ctx.stopping():
                break
            accepted, errs = notify.send(client, delivery, notify.slack_alert(s), [notify.discord_alert(s)])
            if accepted:
                db.execute("UPDATE signalzero.signals SET notified_at = now() WHERE id = %s", (s["id"],))
                stats["alerts_sent"] += 1
            errors += [f"signal {s['id']}: {e}" for e in errs]
    return errors


def run(ctx: StageContext) -> dict[str, Any]:
    stats: dict[str, Any] = {"queued": 0, "analysed": 0, "failed": 0, "alerts_sent": 0}
    ctx.stats["analyse"] = stats
    todo = queue(ctx.cfg.detection.max_analysis_per_run)
    stats["queued"] = len(todo)
    errors: list[str] = []
    if todo and ctx.llm is None and not llm_ready(ctx.cfg):
        # Not a failed attempt: the signals wait until a provider is configured.
        stats["note"] = "no AI provider configured; signals wait for their brief"
        logger.warning(f"{len(todo)} signal(s) wait for a brief: no AI provider is configured")
        todo = []
    if todo:
        llm = ctx.get_llm()
        for signal in todo:
            if ctx.stopping():
                break
            try:
                done = analyse_one(llm, signal)
                stats["analysed"] += 1
                logger.info(f"Signal {signal['id']} analysed: {done['assessment']}, {done['status']}")
            except (LLMError, ValueError) as e:
                stats["failed"] += 1
                attempts = MAX_ATTEMPTS if isinstance(e, ValueError) else signal["attempts"] + 1
                db.execute("UPDATE signalzero.signals SET attempts = %s, last_error = %s WHERE id = %s",
                           (attempts, str(e)[:1000], signal["id"]))
                errors.append(f"signal {signal['id']}: {e}")
                logger.warning(f"Signal {signal['id']} not analysed: {e}")
    alert_errors = send_alerts(ctx, stats)
    if alert_errors:
        stats["alert_errors"] = alert_errors
    problems = errors + alert_errors
    if problems:
        raise StageError("; ".join(problems[:5]) + (f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""))
    return stats
