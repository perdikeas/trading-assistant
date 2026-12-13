"""Settings from environment variables (.env) and config/*.yaml.

Secrets are read here and nowhere else. They are never logged or rendered.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"


def _parse_value(value: str) -> str:
    value = value.strip()
    if value[:1] in ("'", '"'):
        end = value.find(value[0], 1)
        if end != -1:
            return value[1:end]  # quoted: '#' inside is kept, anything after is ignored
        return value.strip("'\"")
    # unquoted: " # note" starts a comment ("abc#def" stays as is)
    for marker in (" #", "\t#"):
        if marker in value:
            value = value.split(marker, 1)[0]
    return value.strip()


def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, optional "export ", # comments,
    quoted values. Variables already in the environment win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = _parse_value(value)


@dataclass(frozen=True)
class SourceConfig:
    id: str
    outlet: str
    kind: str
    tier: str = "other"
    url: str | None = None
    category: str | None = None
    interval: int = 60


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    db_path: Path
    finnhub_api_key: str = field(repr=False)
    user_agent: str
    sources: list[SourceConfig]
    # Host names the web app answers to (blocks DNS-rebinding attacks).
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1")
    # Phone alerts (optional); never logged or shown.
    telegram_bot_token: str = field(default="", repr=False)
    telegram_chat_id: str = field(default="", repr=False)


def load_sources(path: Path) -> list[SourceConfig]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = []
    for item in data.get("sources", []):
        out.append(SourceConfig(**item))
    ids = [s.id for s in out]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate source id in sources.yaml")
    return out


WILDCARD_HOSTS = ("0.0.0.0", "::", "")


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    # Localhost by default. For a phone on the home network, set MERIDIAN_HOST
    # to this computer's LAN address. Never port-forward it.
    host = os.environ.get("MERIDIAN_HOST", "127.0.0.1").strip()
    allowed = ["localhost", "127.0.0.1"]
    if host not in WILDCARD_HOSTS and host not in allowed:
        allowed.append(host)
    for extra in os.environ.get("MERIDIAN_ALLOWED_HOSTS", "").split(","):
        extra = extra.strip()
        if extra and extra not in ("*",) + WILDCARD_HOSTS and extra not in allowed:
            allowed.append(extra)
    return Settings(
        host=host,
        port=int(os.environ.get("MERIDIAN_PORT", "8000")),
        db_path=Path(os.environ.get("MERIDIAN_DB", str(DATA_DIR / "meridian.db"))),
        finnhub_api_key=os.environ.get("FINNHUB_API_KEY", ""),
        user_agent="MERIDIAN/0.1 (personal news reader)",
        sources=load_sources(CONFIG_DIR / "sources.yaml"),
        allowed_hosts=tuple(allowed),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
    )
