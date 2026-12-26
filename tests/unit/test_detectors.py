import numpy as np

from signalzero.detectors import convergent, cross_field, hackernews, vocab_drift


def test_vocab_drift_needs_a_real_jump():
    flat = [1.0] * 20
    assert not vocab_drift.drift_detected(flat)
    assert vocab_drift.drift_detected(flat + [3.0])
    noisy = [1.0, 1.2, 0.9, 1.1, 1.0, 0.8, 1.2, 1.1, 0.9, 1.0, 1.1, 0.9, 1.0, 1.2]
    assert not vocab_drift.drift_detected(noisy + [1.3])
    assert vocab_drift.drift_detected(noisy + [3.0])


def test_vocab_drift_fires_on_short_series():
    # 1.x used River's ADWIN, which never reported drift on series of 30 values or fewer.
    assert vocab_drift.drift_detected([0.5, 0.5, 0.5, 2.0])
    assert not vocab_drift.drift_detected([0.5])


def test_vocab_evaluate_requires_growth():
    history = [{"date": f"2026-12-{d:02d}", "val": 1.0} for d in range(1, 15)]
    assert vocab_drift.evaluate("mixture of experts", 5, 1.5, history + [{"date": "2026-12-15", "val": 1.5}]) is None
    found = vocab_drift.evaluate("mixture of experts", 5, 4.0, history + [{"date": "2026-12-15", "val": 4.0}])
    assert found is not None
    confidence, details = found
    assert 0.5 < confidence <= 0.99
    assert details["term"] == "mixture of experts" and details["mean_prior"] == 1.0


def test_ngrams_skip_stopwords_and_count_phrases():
    counts = vocab_drift.extract_ngrams(["We study sparse mixture routing.", "Sparse mixture routing scales."])
    assert counts.get("sparse mixture routing") == 2
    assert "we" not in counts and "study" in counts
    # Generic research words are stopwords, as in 1.x.
    assert "models" not in vocab_drift.extract_ngrams(["The models work."])


def test_cross_field_intent():
    assert cross_field.classify_citation_intent("We build on the method of [3].") == "methodology"
    assert cross_field.classify_citation_intent("Prior work has shown this.") == "background"
    assert cross_field.classify_citation_intent(None) == "unknown"


def test_cross_field_zscore_uses_prior_without_baseline():
    assert cross_field.relative_zscore(3.5, None) == 2.0
    base = {"paper_count": 50, "avg_field_spread": 2.0, "stddev_field_spread": 0.5}
    assert cross_field.relative_zscore(3.0, base) == 2.0
    thin = {"paper_count": 2, "avg_field_spread": 2.0, "stddev_field_spread": 0.5}
    assert cross_field.relative_zscore(3.5, thin) == 2.0


def test_cross_field_score_rewards_influential_diverse_citations():
    record = {"arxiv_id": "2401.00001", "title": "T", "origin_field": "cs.LG", "published_date": "2026-01-01",
              "all_citing_fields": ["Biology", "Physics", "Medicine", "Economics"],
              "influential_citing_fields": ["Biology", "Physics", "Medicine"],
              "total_citations": 20, "influential_count": 6,
              "citation_contexts": ["We adopt the approach of [1].", "We use their model."]}
    confidence, details = cross_field.score(record, None)
    weak = dict(record, influential_citing_fields=[], influential_count=0,
                citation_contexts=["Prior work has shown this."])
    weak_confidence, _ = cross_field.score(weak, None)
    assert confidence > weak_confidence
    assert details["all_citing_fields"] == record["all_citing_fields"]
    assert details["field_spread"] == 4


def test_convergent_clusters_and_independence():
    a = [1.0, 0.0, 0.0]
    b = [0.99, 0.05, 0.0]
    c = [0.98, 0.0, 0.05]
    far = [0.0, 1.0, 0.0]
    groups = convergent.clusters([a, b, c, far], threshold=0.9, min_size=3)
    assert groups == [[0, 1, 2]]
    assert convergent.independent([["Ann Lee"], ["Bo Chen"], ["Cy Diaz"]])
    assert not convergent.independent([["Ann Lee", "X"], ["Ann Lee"], ["Cy Diaz"]])


def test_convergent_novelty():
    centroid = np.array([1.0, 0.0])
    assert convergent.novelty(centroid, []) == 1.0
    assert convergent.novelty(centroid, [[1.0, 0.0]]) < 0.01
    assert convergent.novelty(centroid, [[0.0, 1.0]]) > 0.99


def test_hn_confidence_is_capped():
    assert hackernews.confidence(15, 0) < hackernews.confidence(150, 100) <= 0.99
