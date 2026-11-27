"""Scratch: which candidate company names are absent from the whole corpus?"""

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from app.evalkit import AbsenceQuery, scan_document

CANDIDATES = [
    "Klarna",
    "ByteDance",
    "Shein",
    "Databricks",
    "Revolut",
    "Anduril",
    "Brex",
    "Ramp",
    "Chime",
    "Plaid",
    "Nubank",
    "UiPath",
    "HashiCorp",
    "Snowflake",
    "Palantir",
    "OpenAI",
    "Anthropic",
    "Stripe",
    "Rivian",
    "Spotify",
    "FTX",
    "SpaceX",
    "Wirecard",
    "Theranos",
    "WeWork",
    "Juul",
    "Vice Media",
    "BuzzFeed",
]


def scan(args: tuple[str, bytes, str]) -> tuple[str, dict[str, bool]]:
    key, data, filename = args
    queries = [
        AbsenceQuery(qid=c, text=c, case_sensitive=False, exclude=frozenset()) for c in CANDIDATES
    ]
    result = scan_document(data, filename, [], queries)
    return key, result.absence


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "eval/corpus-manifest.json").read_text(encoding="utf-8"))
    tasks = []
    for doc in manifest["documents"]:
        path = (
            root / doc["fixture_path"]
            if doc["fixture_path"]
            else root / "data/edgar" / doc["edgar"]["filename"]
        )
        tasks.append((doc["corpus_key"], path.read_bytes(), path.name))
    hits: dict[str, list[str]] = {c: [] for c in CANDIDATES}
    with ProcessPoolExecutor(max_workers=8) as pool:
        for key, absence in pool.map(scan, tasks):
            for c, present in absence.items():
                if present:
                    hits[c].append(key)
    for c in CANDIDATES:
        print(f"{c:<12} {'ABSENT' if not hits[c] else f'present in {len(hits[c])} docs'}")


if __name__ == "__main__":
    main()
