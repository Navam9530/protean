"""Rebuild src/protean/catalogue.json from models.dev. Run it by hand before a release:

    uv run python scripts/update_catalogue.py

The script has no rule about any single model. It keeps the chat models of the providers Protean
supports, as models.dev describes them, newest first. What to do with the result is yours: read
`git diff src/protean/catalogue.json` to see which models were added and removed, edit the file by
hand where models.dev is wrong or a model does not belong, and commit it with the release. A new run
overwrites those edits, so you make them again.
"""

import json
from pathlib import Path

import httpx2

SOURCE = "https://models.dev/api.json"
PROVIDERS = ("anthropic", "openai", "google")
OUT = Path(__file__).resolve().parents[1] / "src" / "protean" / "catalogue.json"


def model(m: dict) -> dict:
    """One model as the catalogue has it. A key models.dev has no value for is left out."""
    limit = m.get("limit") or {}
    cost = m.get("cost") or {}
    modalities = m.get("modalities") or {}
    out: dict = {
        "name": m.get("name"),
        "tools": bool(m.get("tool_call")),
        "reasoning": bool(m.get("reasoning")),
        "modalities": {
            "input": modalities.get("input") or [],
            "output": modalities.get("output") or [],
        },
        "limit": {k: limit[k] for k in ("context", "input", "output") if limit.get(k)},
    }
    prices = {
        ours: cost[theirs]
        for theirs, ours in (
            ("input", "input"),
            ("output", "output"),
            ("cache_read", "cacheRead"),
            ("cache_write", "cacheWrite"),
        )
        if cost.get(theirs) is not None
    }
    if prices:
        out["cost"] = prices
    if m.get("release_date"):
        out["released"] = m["release_date"]
    if m.get("status") == "deprecated":
        out["deprecated"] = True
    return out


def main() -> None:
    answer = httpx2.get(SOURCE, timeout=180, follow_redirects=True)
    answer.raise_for_status()
    source = answer.json()
    catalogue = {}
    for provider in PROVIDERS:
        found = source[provider]
        # models.dev leaves the type of a chat model out, and gives the others one
        chat = {
            mid: model(m)
            for mid, m in found["models"].items()
            if m.get("type") in (None, "chat")
        }
        # by id first, so that models of one day keep a fixed order, then newest first
        newest = sorted(chat.items())
        newest.sort(key=lambda item: item[1].get("released", ""), reverse=True)
        catalogue[provider] = {"name": found["name"], "models": dict(newest)}
    OUT.write_text(
        json.dumps(catalogue, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    count = sum(len(p["models"]) for p in catalogue.values())
    print(f"Wrote {count} models of {len(catalogue)} providers to {OUT}")


if __name__ == "__main__":
    main()
