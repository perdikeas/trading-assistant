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


def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, # comments. Existing env wins."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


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


def load_sources(path: Path) -> list[SourceConfig]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = []
    for item in data.get("sources", []):
        out.append(SourceConfig(**item))
    ids = [s.id for s in out]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate source id in sources.yaml")
    return out


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    return Settings(
        # Localhost by default. Set MERIDIAN_HOST=0.0.0.0 in .env to reach it
        # from a phone on the home network. Never port-forward it.
        host=os.environ.get("MERIDIAN_HOST", "127.0.0.1"),
        port=int(os.environ.get("MERIDIAN_PORT", "8000")),
        db_path=Path(os.environ.get("MERIDIAN_DB", str(DATA_DIR / "meridian.db"))),
        finnhub_api_key=os.environ.get("FINNHUB_API_KEY", ""),
        user_agent="MERIDIAN/0.1 (personal news reader)",
        sources=load_sources(CONFIG_DIR / "sources.yaml"),
    )
