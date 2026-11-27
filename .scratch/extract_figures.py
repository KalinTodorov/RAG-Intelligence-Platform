"""Scratch: dollar-figure sentences for specific accessions."""

import json
import re
import sys
from pathlib import Path

from app.parsers import parse_document

FIG = re.compile(r"\$\s?[\d,]+(?:\.\d+)?\s?(?:billion|million)", re.I)
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "eval/corpus-manifest.json").read_text(encoding="utf-8"))
    wanted = set(sys.argv[1].split(","))
    for doc in manifest["documents"]:
        if doc["corpus_key"] not in wanted:
            continue
        path = root / "data/edgar" / doc["edgar"]["filename"]
        print(f"\n=== {doc['corpus_key']} {doc['ticker']} {doc['filed']} ===")
        seen: set[str] = set()
        count = 0
        for block in parse_document(path.read_bytes(), path.name):
            if block.heading:
                continue
            for sent in SENT_SPLIT.split(block.text):
                sent = sent.strip()
                if not 40 <= len(sent) <= 300 or sent in seen:
                    continue
                if FIG.search(sent) and not sent.startswith(("|", "Adjustment", "Adjustments")):
                    seen.add(sent)
                    print(sent)
                    count += 1
                    if count >= 25:
                        break
            if count >= 25:
                break


if __name__ == "__main__":
    main()
