"""Entry point: logging setup and main(), without starting a server."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

import pytest
from fastapi import FastAPI

import meridian.__main__ as entry

from .conftest import DUMMY_KEY, make_settings


@pytest.fixture
def restore_logging():
    root = logging.getLogger()
    saved = (list(root.handlers), root.level,
             logging.getLogger("httpx").level, logging.getLogger("apscheduler").level)
    yield
    for h in list(root.handlers):
        if h not in saved[0]:
            root.removeHandler(h)
            h.close()
    root.setLevel(saved[1])
    logging.getLogger("httpx").setLevel(saved[2])
    logging.getLogger("apscheduler").setLevel(saved[3])


def test_setup_logging(tmp_path, monkeypatch, restore_logging):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(entry, "DATA_DIR", data_dir)
    before = set(logging.getLogger().handlers)
    entry.setup_logging()
    assert data_dir.is_dir()
    added = [h for h in logging.getLogger().handlers if h not in before]
    files = [h for h in added if isinstance(h, RotatingFileHandler)]
    assert len(files) == 1
    fh = files[0]
    assert fh.baseFilename == str(data_dir / "meridian.log")
    assert fh.maxBytes == 2_000_000 and fh.backupCount == 2
    assert any(type(h) is logging.StreamHandler for h in added)
    assert logging.getLogger().level == logging.INFO
    # httpx logs full request URLs at INFO; they must be suppressed
    assert logging.getLogger("httpx").level == logging.WARNING
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert logging.getLogger("apscheduler").level == logging.WARNING


def test_main_runs_uvicorn_on_configured_host(tmp_path, monkeypatch, caplog):
    settings = make_settings(tmp_path, key=DUMMY_KEY)
    calls = {}
    monkeypatch.setattr(entry, "setup_logging", lambda: calls.setdefault("logging", True))
    monkeypatch.setattr(entry, "load_settings", lambda: settings)

    def fake_run(app, **kwargs):
        calls["app"], calls["kwargs"] = app, kwargs

    monkeypatch.setattr(entry.uvicorn, "run", fake_run)
    with caplog.at_level(logging.INFO, logger="meridian"):
        entry.main()
    try:
        assert calls["logging"] is True
        assert isinstance(calls["app"], FastAPI)
        assert calls["kwargs"] == {"host": "127.0.0.1", "port": 0,
                                   "log_level": "warning", "access_log": False}
        assert "starting on http://127.0.0.1:0 with 1 sources" in caplog.text
        assert DUMMY_KEY not in caplog.text
    finally:
        calls["app"].state.db.close()


@pytest.mark.filterwarnings("ignore:.*found in sys.modules:RuntimeWarning")
def test_module_entry_point(tmp_path, monkeypatch, restore_logging):
    """`python -m meridian` calls main(); run it with everything stubbed."""
    import runpy

    import meridian.config as config

    settings = make_settings(tmp_path)
    ran = []
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")  # no writes to repo data/
    monkeypatch.setattr(config, "load_settings", lambda: settings)  # never reads .env
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: ran.append(app))
    runpy.run_module("meridian.__main__", run_name="__main__")
    assert len(ran) == 1
    assert (tmp_path / "data" / "meridian.log").exists()
    ran[0].state.db.close()


def test_build_pipeline_uses_repo_config(tmp_path):
    from meridian.db import Database
    from meridian.embed import HashingEmbedder

    db = Database(tmp_path / "t.db")
    try:
        p = entry.build_pipeline(db)
        assert isinstance(p.embedder, HashingEmbedder)  # stubbed in conftest
        assert p.cfg.window_hours == 12
        assert any(i.id == "gold" for i in p.tagger.instruments)
    finally:
        db.close()
