"""Run with: python -m meridian"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

import uvicorn

from .config import DATA_DIR, load_settings
from .web import create_app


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
    logging.getLogger("meridian").info(
        "starting on http://%s:%d with %d sources", settings.host, settings.port,
        len(settings.sources))
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port,
                log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
