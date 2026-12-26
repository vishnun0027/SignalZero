"""Local sentence embeddings (all-MiniLM-L6-v2, 384 dimensions).

The model is loaded on first use and shared by all threads. It is the model
1.x used, so imported embeddings stay comparable. A failure raises: random
vectors would silently corrupt the convergent-discovery detector.
"""

import threading
from typing import Any

from loguru import logger

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
DIMENSIONS = 384
MAX_CHARS = 4000

_model: Any = None
_lock = threading.Lock()


def get_model() -> Any:
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from sentence_transformers import SentenceTransformer

                logger.info(f"Loading embedding model {MODEL_NAME}")
                _model = SentenceTransformer(MODEL_NAME, device="cpu")
                logger.info("Embedding model loaded")
    return _model


def embed(text: str) -> list[float]:
    vector = get_model().encode(text[:MAX_CHARS], normalize_embeddings=False)
    return [float(x) for x in vector.tolist()]
