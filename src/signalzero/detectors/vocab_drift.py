"""Vocabulary emergence detector.

Tracks how often each candidate term (1- to 3-word phrase) appears in recent
abstracts, per 10,000 words, once a day, and flags terms whose latest frequency
jumps well above their own history.

1.x fed these short histories (at most 30 values) to River's ADWIN, which only
tests for drift every 32 updates, so it never fired. The Z-score test below was
1.x's fallback and is now the detector.
"""

import datetime
import re
from typing import Any

from loguru import logger

from signalzero import db, signals

LOOKBACK_DAYS = 14
HISTORY_LENGTH = 30
DEDUP_DAYS = 7
WINDOW = 14
Z_THRESHOLD = 2.5
GROWTH = 1.8

STOPWORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are", "arent", "as", "at",
    "be", "because", "been", "before", "being", "below", "between", "both", "but", "by", "cant", "cannot", "could",
    "did", "didnt", "do", "does", "doesnt", "doing", "dont", "down", "during", "each", "few", "for", "from", "further",
    "had", "hadnt", "has", "hasnt", "have", "havent", "having", "he", "hed", "hell", "hes", "her", "here", "heres",
    "hers", "herself", "him", "himself", "his", "how", "hows", "i", "id", "ill", "im", "ive", "if", "in", "into", "is",
    "isnt", "it", "its", "itself", "lets", "me", "more", "most", "mustnt", "my", "myself", "no", "nor", "not", "of", "off",
    "on", "once", "only", "or", "other", "ought", "our", "ours", "ourselves", "out", "over", "own", "same", "shant", "she",
    "shed", "shell", "shes", "should", "shouldnt", "so", "some", "such", "than", "that", "thats", "the", "their", "theirs",
    "them", "themselves", "then", "there", "theres", "these", "they", "theyd", "theyll", "theyre", "theyve", "this",
    "those", "through", "to", "too", "under", "until", "up", "very", "was", "wasnt", "we", "wed", "well", "were", "weve",
    "werent", "what", "whats", "when", "whens", "where", "wheres", "which", "while", "who", "whos", "whom", "why", "whys",
    "with", "wont", "would", "wouldnt", "you", "youd", "youll", "youre", "youve", "your", "yours", "yourself", "yourselves",
    # Research-specific generic terms
    "paper", "method", "proposed", "propose", "results", "approach", "model", "models", "algorithm", "dataset", "task",
    "performance", "state", "art", "accuracy", "experimental", "experiments", "evaluation", "framework", "system",
}


def clean_and_tokenize(text: str) -> list[str]:
    text = re.sub(r"[^a-z0-9\s-]", "", text.lower())
    return [t for t in text.split() if t not in STOPWORDS and len(t) > 2]


def extract_ngrams(abstracts: list[str], n_values: list[int] | None = None) -> dict[str, int]:
    """Counts cleaned 1-, 2- and 3-grams; n-grams containing digits are skipped."""
    counts: dict[str, int] = {}
    for abstract in abstracts:
        tokens = clean_and_tokenize(abstract)
        for n in n_values or [1, 2, 3]:
            for i in range(len(tokens) - n + 1):
                gram = " ".join(tokens[i:i + n])
                if not re.search(r"\d", gram):
                    counts[gram] = counts.get(gram, 0) + 1
    return counts


def drift_detected(values: list[float], window: int = WINDOW, threshold: float = Z_THRESHOLD) -> bool:
    """True when the last value is a significant upward jump over the values before it."""
    recent = values[-window:]
    if len(recent) < 2:
        return False
    prior, current = recent[:-1], recent[-1]
    mean = sum(prior) / len(prior)
    std = (sum((x - mean) ** 2 for x in prior) / len(prior)) ** 0.5
    if std == 0:
        return current > mean + 1.0
    return (current - mean) / std > threshold


def evaluate(term: str, count: int, rel_freq: float, history: list[dict]) -> tuple[float, dict] | None:
    """The signal (confidence, details) for one term, or None."""
    values = [h["val"] for h in history]
    if len(values) < 2 or not drift_detected(values):
        return None
    mean_prior = sum(values[:-1]) / len(values[:-1])
    if rel_freq <= mean_prior * GROWTH:
        return None
    confidence = min(0.99, 0.5 + (rel_freq - mean_prior) / (mean_prior + 1e-5) * 0.1)
    return confidence, {"term": term, "count": count, "frequency_history": history,
                        "mean_prior": mean_prior, "current_rel_freq": rel_freq}


def run(cfg: Any, today: datetime.date | None = None) -> dict[str, Any]:
    today = today or datetime.date.today()
    rows = db.fetch_all("SELECT abstract FROM signalzero.papers WHERE published_date >= %s",
                        (today - datetime.timedelta(days=LOOKBACK_DAYS),))
    if not rows:
        logger.warning("No recent papers; vocabulary detector skipped")
        return {"terms": 0, "signals": 0, "note": "no papers in the last 14 days"}
    abstracts = [r["abstract"] for r in rows]
    total_tokens = sum(len(clean_and_tokenize(a)) for a in abstracts)
    counts = {t: n for t, n in extract_ngrams(abstracts).items() if n >= cfg.detection.vocab_drift_min_count}
    if not counts or not total_tokens:
        return {"terms": 0, "signals": 0}
    freq = {t: n / total_tokens * 10000 for t, n in counts.items()}

    with db.conn() as c:
        # One value per term and day: the first run of the day sets it.
        with c.cursor() as cur:
            cur.executemany(
                "INSERT INTO signalzero.term_history (term, day, rel_freq) VALUES (%s, %s, %s) "
                "ON CONFLICT (term, day) DO NOTHING",
                [(t, today, f) for t, f in freq.items()],
            )
        history_rows = c.execute(
            """SELECT term, day, rel_freq FROM (
                   SELECT term, day, rel_freq, row_number() OVER (PARTITION BY term ORDER BY day DESC) AS rn
                     FROM signalzero.term_history WHERE term = ANY(%s)) h
                WHERE rn <= %s ORDER BY term, day""",
            (list(freq), HISTORY_LENGTH),
        ).fetchall()
    history: dict[str, list[dict]] = {}
    for r in history_rows:
        history.setdefault(r["term"], []).append({"date": str(r["day"]), "val": round(float(r["rel_freq"]), 6)})

    created = 0
    for term, count in counts.items():
        found = evaluate(term, count, freq[term], history.get(term, []))
        if found and signals.record("vocab_drift", term, found[0], found[1], DEDUP_DAYS):
            created += 1
    return {"terms": len(counts), "signals": created}
