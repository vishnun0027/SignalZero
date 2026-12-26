"""Rolling per-field statistics for adaptive cross-field detection.

For each origin field (the arXiv category of ingested papers), the mean and
standard deviation of field spread, the number of distinct fields citing a
paper. The detector turns a paper's spread into a Z-score against its peers.
"""

from loguru import logger

from signalzero import db

MIN_PAPERS = 5


def compute() -> int:
    """Recomputes all baselines. Returns the number of fields updated."""
    with db.conn() as c:
        rows = c.execute(
            """WITH spread AS (
                   SELECT w.key, w.primary_field AS origin_field,
                          count(DISTINCT cw.primary_field) AS field_spread
                     FROM signalzero.works w
                     JOIN signalzero.citations e ON e.cited_key = w.key
                     JOIN signalzero.works cw ON cw.key = e.citing_key
                    WHERE w.published_date IS NOT NULL AND w.primary_field IS NOT NULL
                    GROUP BY w.key, w.primary_field)
               SELECT origin_field, avg(field_spread) AS mean_spread,
                      coalesce(stddev_samp(field_spread), 0) AS std_spread, count(*) AS paper_count
                 FROM spread GROUP BY origin_field HAVING count(*) >= %s""",
            (MIN_PAPERS,),
        ).fetchall()
        for r in rows:
            c.execute(
                """INSERT INTO signalzero.cross_field_baselines
                       (origin_field, avg_field_spread, stddev_field_spread, paper_count, computed_at)
                   VALUES (%s, %s, %s, %s, now())
                   ON CONFLICT (origin_field) DO UPDATE SET avg_field_spread = EXCLUDED.avg_field_spread,
                       stddev_field_spread = EXCLUDED.stddev_field_spread, paper_count = EXCLUDED.paper_count,
                       computed_at = now()""",
                # A floor on the deviation avoids division by zero in the Z-score.
                (r["origin_field"], float(r["mean_spread"]), max(0.1, float(r["std_spread"])), r["paper_count"]),
            )
    logger.info(f"Cross-field baselines updated for {len(rows)} fields")
    return len(rows)


def load() -> dict[str, dict]:
    return {r["origin_field"]: r for r in db.fetch_all("SELECT * FROM signalzero.cross_field_baselines")}
