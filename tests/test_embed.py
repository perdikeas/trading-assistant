"""embed.py: real-model wrapper and fallback, using a fake sentence_transformers
module. Nothing is downloaded and no network is touched."""

from __future__ import annotations

import logging
import sys
import types

import numpy as np
import pytest

from meridian import embed
from meridian.embed import HashingEmbedder, SentenceEmbedder
from meridian.embed import make_embedder as real_make_embedder  # conftest stubs embed.make_embedder


class FakeModel:
    instances: list[dict] = []
    fail_local = False
    fail_always = False

    def __init__(self, name, cache_folder=None, device=None, local_files_only=False):
        FakeModel.instances.append({"name": name, "cache": cache_folder, "device": device,
                                    "local": local_files_only})
        if FakeModel.fail_always or (FakeModel.fail_local and local_files_only):
            raise OSError("model not on disk")

    def encode(self, texts, normalize_embeddings=False, convert_to_numpy=False,
               show_progress_bar=True):
        assert normalize_embeddings and convert_to_numpy and not show_progress_bar
        return np.ones((len(texts), 3), dtype=np.float64)


@pytest.fixture
def fake_st(monkeypatch):
    FakeModel.instances = []
    FakeModel.fail_local = False
    FakeModel.fail_always = False
    mod = types.ModuleType("sentence_transformers")
    mod.SentenceTransformer = FakeModel
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)
    return FakeModel


def test_loads_from_disk_without_download(fake_st, tmp_path):
    cache = tmp_path / "models" / "sub"
    e = SentenceEmbedder("fake/model", cache)
    assert cache.is_dir()  # created on first use
    assert fake_st.instances == [{"name": "fake/model", "cache": str(cache), "device": "cpu",
                                  "local": True}]
    assert e.name == "fake/model"


def test_downloads_once_when_not_on_disk(fake_st, tmp_path, caplog):
    fake_st.fail_local = True
    with caplog.at_level(logging.INFO, logger="meridian.embed"):
        SentenceEmbedder("fake/model", tmp_path)
    assert [i["local"] for i in fake_st.instances] == [True, False]
    assert "downloading embedding model" in caplog.text


def test_encode_returns_float32_and_handles_empty(fake_st, tmp_path):
    e = SentenceEmbedder("fake/model", tmp_path)
    v = e.encode(["Gold rises", "Oil falls"])
    assert v.shape == (2, 3) and v.dtype == np.float32
    empty = e.encode([])
    assert empty.shape == (0, 0) and empty.dtype == np.float32


def test_make_embedder_uses_real_model_when_available(fake_st, tmp_path):
    assert isinstance(real_make_embedder("fake/model", tmp_path), SentenceEmbedder)


def test_make_embedder_falls_back_when_model_fails(fake_st, tmp_path, caplog):
    fake_st.fail_always = True
    with caplog.at_level(logging.WARNING, logger="meridian.embed"):
        e = real_make_embedder("fake/model", tmp_path)
    assert isinstance(e, HashingEmbedder)
    assert "embedding model unavailable (OSError)" in caplog.text  # logged, never silent


def test_make_embedder_falls_back_when_package_missing(monkeypatch, tmp_path, caplog):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)  # import fails
    with caplog.at_level(logging.WARNING, logger="meridian.embed"):
        e = real_make_embedder("fake/model", tmp_path)
    assert isinstance(e, HashingEmbedder)
    assert "ImportError" in caplog.text or "ModuleNotFoundError" in caplog.text


def test_telemetry_disabled_by_default():
    import os
    assert os.environ.get("HF_HUB_DISABLE_TELEMETRY") == "1"
    assert embed.HashingEmbedder.name == "word-hashing fallback"
