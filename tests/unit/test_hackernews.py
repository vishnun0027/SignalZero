import pytest

from signalzero.core.detectors.hackernews import links_to_paper


@pytest.mark.parametrize("url,expected", [
    ("https://arxiv.org/abs/2612.06311", True),
    ("https://arxiv.org/pdf/2612.06311v2.pdf", True),
    ("https://www.alphaxiv.org/abs/2612.06311", True),
    ("https://arxiv.org/abs/2612.06312", False),
    ("https://arxiv.org/abs/2612.063110", False),
    ("https://example.com/12612.06311", False),
    ("", False),
    (None, False),
])
def test_links_to_paper(url, expected):
    assert links_to_paper(url, "2612.06311v1") is expected
