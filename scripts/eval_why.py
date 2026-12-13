"""Measure the "why it matters" directions against the strict-mode test set
(tests/why_cases.py: textbook reactions, and cases that must get none).

Runs the real local model (Ollama on this computer, free). Not part of the
test suite. Usage:

    .venv/bin/python scripts/eval_why.py                 # model from config/assistant.yaml
    .venv/bin/python scripts/eval_why.py qwen2.5:7b      # another model
    .venv/bin/python scripts/eval_why.py qwen2.5:3b 20   # only the first 20 cases

Code decides directions; the model must fill the same form twice for them
to be shown. WRONG counts shown directions that are false, including any
direction on a case that must have none: it must be 0. "Dropped" directions
are left out (the model's form did not match), which is safe.
"""

from __future__ import annotations

import asyncio
import dataclasses
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from meridian import why  # noqa: E402
from meridian.tagging import load_instruments  # noqa: E402

from tests.why_cases import CASES  # noqa: E402


async def main(model: str | None, limit: int | None) -> int:
    cfg, _ = why.load_assistant_config(ROOT / "config" / "assistant.yaml")
    if model:
        cfg = dataclasses.replace(cfg, model=model)
    ins = {i.id: i for i in load_instruments(ROOT / "config" / "instruments.yaml")}
    right = wrong = dropped = rejected = 0
    started = time.time()
    cases = CASES[:limit] if limit else CASES
    async with httpx.AsyncClient(trust_env=False) as client:
        for news, tags, expected in cases:
            result = await why.write_line(client, cfg, [news], [(i, ins[i].name) for i in tags])
            shown = result.moves
            rejected += result.text is None
            bad = {i: w for i, w in shown.items() if expected.get(i) != w}
            right += len(shown) - len(bad)
            wrong += len(bad)
            dropped += len(expected) - (len(shown) - len(bad))
            mark = "WRONG" if bad else ("ok" if shown == expected else "--")
            print(f"{mark:5} | {news}\n      | {result.line or '-'} [{result.status}]"
                  + (f"\n      | wrong: {bad}" if bad else ""))
    print(f"\nmodel {cfg.model}: {len(cases)} cases, "
          f"{sum(len(e) for _, _, e in cases)} expected directions, {time.time() - started:.0f} s")
    print(f"shown right: {right}   WRONG: {wrong}   dropped: {dropped}   lines rejected: {rejected}")
    return 1 if wrong else 0


if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(asyncio.run(main(args[0] if args else None, int(args[1]) if len(args) > 1 else None)))
