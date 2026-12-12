"""Sentence embeddings for story matching and tagging.

The real model (sentence-transformers, run locally on the CPU) is downloaded
once from Hugging Face into the git-ignored models/ folder; after that it is
loaded from disk only. If it can't be loaded, a simple word-hashing embedder
takes over so the app keeps working (matching then relies on shared words).
"""

from __future__ import annotations

import logging
import os
import zlib
from pathlib import Path

import numpy as np

from .text import tokens

os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
log = logging.getLogger("meridian.embed")


class HashingEmbedder:
    """Bag of words hashed into a fixed-size unit vector. Deterministic."""

    name = "word-hashing fallback"

    def __init__(self, dim: int = 512):
        self.dim = dim

    def encode(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for t in tokens(text):
                out[row, zlib.crc32(t.encode()) % self.dim] += 1.0
            norm = np.linalg.norm(out[row])
            if norm:
                out[row] /= norm
        return out


class SentenceEmbedder:
    def __init__(self, model_name: str, cache_dir: Path):
        from sentence_transformers import SentenceTransformer  # heavy import

        self.name = model_name
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:  # no network if the model is already on disk
            self._model = SentenceTransformer(model_name, cache_folder=str(cache_dir),
                                              device="cpu", local_files_only=True)
        except Exception:  # noqa: BLE001 - first run: download once
            log.info("downloading embedding model %s (one time)", model_name)
            self._model = SentenceTransformer(model_name, cache_folder=str(cache_dir),
                                              device="cpu")

    def encode(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        v = self._model.encode(list(texts), normalize_embeddings=True,
                               convert_to_numpy=True, show_progress_bar=False)
        return np.asarray(v, dtype=np.float32)


def make_embedder(model_name: str, cache_dir: Path):
    """The real model if possible, else the fallback (logged, never silent)."""
    try:
        return SentenceEmbedder(model_name, cache_dir)
    except Exception as exc:  # noqa: BLE001
        log.warning("embedding model unavailable (%s); using %s",
                    type(exc).__name__, HashingEmbedder.name)
        return HashingEmbedder()
