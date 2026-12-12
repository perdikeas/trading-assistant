"""Settings, .env loading and sources.yaml. Never reads the real .env."""

from __future__ import annotations

import os

import pytest

from meridian import config
from meridian.config import SourceConfig, load_dotenv, load_settings, load_sources

from .conftest import DUMMY_KEY

ENV_KEYS = ["MT_PLAIN", "MT_DQ", "MT_SQ", "MT_SPACED", "MT_EMPTY", "MT_EXISTING",
            "MT_EQ", "MT_AFTER_BLANK"]


@pytest.fixture
def clean_env(monkeypatch):
    """Make sure the test keys are absent now and removed again afterwards."""
    for k in ENV_KEYS:
        monkeypatch.setenv(k, "x")
        monkeypatch.delenv(k)
    return monkeypatch


def test_load_dotenv_parses_lines(tmp_path, clean_env):
    env = tmp_path / "test.env"
    env.write_text(
        "# a comment line\n"
        "\n"
        "   \n"
        "MT_PLAIN=plain\n"
        'MT_DQ="double quoted"\n'
        "MT_SQ='single quoted'\n"
        "  MT_SPACED  =  spaced value  \n"
        "MT_EMPTY=\n"
        "MT_EQ=a=b=c\n"
        "not a key value line\n"
        "=no key\n"
        "   # indented comment=ignored\n"
        "MT_AFTER_BLANK=yes\n",
        encoding="utf-8",
    )
    load_dotenv(env)
    assert os.environ["MT_PLAIN"] == "plain"
    assert os.environ["MT_DQ"] == "double quoted"
    assert os.environ["MT_SQ"] == "single quoted"
    assert os.environ["MT_SPACED"] == "spaced value"
    assert os.environ["MT_EMPTY"] == ""
    assert os.environ["MT_EQ"] == "a=b=c"
    assert os.environ["MT_AFTER_BLANK"] == "yes"
    assert "not a key value line" not in os.environ
    assert "" not in os.environ
    assert not any(k.startswith("#") for k in os.environ)


def test_load_dotenv_existing_env_wins(tmp_path, clean_env):
    clean_env.setenv("MT_EXISTING", "from-shell")
    env = tmp_path / "test.env"
    env.write_text("MT_EXISTING=from-file\n", encoding="utf-8")
    load_dotenv(env)
    assert os.environ["MT_EXISTING"] == "from-shell"


def test_load_dotenv_missing_file_is_noop(tmp_path, clean_env):
    before = dict(os.environ)
    load_dotenv(tmp_path / "does-not-exist.env")
    load_dotenv(tmp_path)  # a directory is not a file either
    assert dict(os.environ) == before


def test_load_sources_defaults(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text("sources:\n  - {id: a, outlet: A, kind: rss, url: 'https://a.example/'}\n"
                 "  - {id: f, outlet: F, kind: finnhub, category: forex, interval: 120}\n")
    a, f = load_sources(p)
    assert a == SourceConfig(id="a", outlet="A", kind="rss", tier="other",
                             url="https://a.example/", category=None, interval=60)
    assert f.category == "forex" and f.interval == 120 and f.url is None


def test_load_sources_duplicate_id_raises(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text("sources:\n  - {id: a, outlet: A, kind: rss}\n  - {id: a, outlet: B, kind: rss}\n")
    with pytest.raises(ValueError, match="duplicate"):
        load_sources(p)


@pytest.mark.parametrize("text", ["", "# only a comment\n", "sources: []\n", "other: 1\n"])
def test_load_sources_empty(tmp_path, text):
    p = tmp_path / "sources.yaml"
    p.write_text(text)
    assert load_sources(p) == []


def test_load_sources_unknown_field_rejected(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text("sources:\n  - {id: a, outlet: A, kind: rss, typo_field: 1}\n")
    with pytest.raises(TypeError):
        load_sources(p)


def test_load_sources_yaml_is_safe_loaded(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text("sources: !!python/object/apply:os.system ['true']\n")
    with pytest.raises(Exception) as ei:
        load_sources(p)
    assert "ConstructorError" in type(ei.value).__name__


def test_shipped_sources_yaml_is_valid():
    """The committed config/sources.yaml: unique ids, known kinds, https only,
    polite intervals, and no key-like query parameters."""
    sources = load_sources(config.CONFIG_DIR / "sources.yaml")
    assert sources
    assert len({s.id for s in sources}) == len(sources)
    for s in sources:
        assert s.kind in ("rss", "finnhub"), s.id
        assert s.tier in ("official", "major", "other"), s.id
        assert s.interval >= 60, s.id
        if s.kind == "rss":
            assert s.url and s.url.startswith("https://"), s.id
        else:
            assert s.url is None and s.category in ("general", "forex"), s.id
        for word in ("token", "apikey", "api_key", "key=", "secret"):
            assert word not in (s.url or "").lower(), s.id


@pytest.fixture
def isolated_settings_env(tmp_path, monkeypatch):
    """load_settings without reading the real .env or config dir."""
    calls = []
    monkeypatch.setattr(config, "load_dotenv", lambda path: calls.append(path))
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "sources.yaml").write_text("sources:\n  - {id: a, outlet: A, kind: rss}\n")
    monkeypatch.setattr(config, "CONFIG_DIR", cfg_dir)
    for k in ("MERIDIAN_HOST", "MERIDIAN_PORT", "MERIDIAN_DB", "FINNHUB_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    return calls


def test_load_settings_defaults(isolated_settings_env):
    s = load_settings()
    assert isolated_settings_env == [config.ROOT / ".env"]
    assert s.host == "127.0.0.1"  # localhost only by default
    assert s.port == 8000
    assert s.db_path == config.DATA_DIR / "meridian.db"
    assert s.finnhub_api_key == ""
    assert [x.id for x in s.sources] == ["a"]
    assert "MERIDIAN" in s.user_agent


def test_load_settings_from_env(isolated_settings_env, monkeypatch, tmp_path):
    monkeypatch.setenv("MERIDIAN_HOST", "0.0.0.0")
    monkeypatch.setenv("MERIDIAN_PORT", "8123")
    monkeypatch.setenv("MERIDIAN_DB", str(tmp_path / "x.db"))
    monkeypatch.setenv("FINNHUB_API_KEY", DUMMY_KEY)
    s = load_settings()
    assert (s.host, s.port, s.db_path) == ("0.0.0.0", 8123, tmp_path / "x.db")
    assert s.finnhub_api_key == DUMMY_KEY


def test_finnhub_key_not_in_repr(isolated_settings_env, monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", DUMMY_KEY)
    s = load_settings()
    assert DUMMY_KEY not in repr(s)
    assert DUMMY_KEY not in str(s)
    assert DUMMY_KEY not in f"{s!r} {s}"


def test_settings_are_frozen(isolated_settings_env):
    s = load_settings()
    with pytest.raises(Exception):
        s.host = "0.0.0.0"  # type: ignore[misc]
