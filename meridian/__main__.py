"""Run with: python -m meridian"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

import uvicorn

from .config import CONFIG_DIR, DATA_DIR, ROOT, WILDCARD_HOSTS, load_settings
from .web import create_app


def build_pipeline(db):
    """Story matching with the local embedding model (falls back to word hashing)."""
    from .embed import make_embedder
    from .pipeline import Pipeline
    from .scoring import load_scoring
    from .stories import load_match_config
    from .tagging import load_instruments

    cfg = load_match_config(CONFIG_DIR / "matching.yaml")
    instruments = load_instruments(CONFIG_DIR / "instruments.yaml")
    return Pipeline(db, make_embedder(cfg.model, ROOT / "models"), instruments, cfg,
                    load_scoring(CONFIG_DIR / "scoring.yaml"))


def setup_logging() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(),
              RotatingFileHandler(DATA_DIR / "meridian.log", maxBytes=2_000_000, backupCount=2)):
        h.setFormatter(fmt)
        root.addHandler(h)
    # httpx logs full request URLs at INFO; keep them out of the log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


def main() -> None:
    setup_logging()
    settings = load_settings()
    log = logging.getLogger("meridian")
    log.info("starting on http://%s:%d with %d sources", settings.host, settings.port,
             len(settings.sources))
    if settings.host in WILDCARD_HOSTS:
        log.warning("MERIDIAN_HOST=%s listens on every network this computer joins "
                    "(including public Wi-Fi). Prefer your home LAN address.", settings.host)
    uvicorn.run(create_app(settings, pipeline_factory=build_pipeline), host=settings.host, port=settings.port,
                log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
