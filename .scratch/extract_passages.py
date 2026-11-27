"""Scratch helper (ticket 11 drafting): pull candidate verbatim sentences
from parsed corpus documents, per block so passages stay chunk-citable."""

import json
import re
import sys
from pathlib import Path

from app.parsers import parse_document

REV_RE = re.compile(
    r"(net sales|total revenue|net revenue|revenues? (was|of|increased|decreased|were))",
    re.I,
)

PATTERNS = [
    ("revenue", REV_RE),
    ("net-income", re.compile(r"net income", re.I)),
    ("rnd", re.compile(r"research and development", re.I)),
    ("employees", re.compile(r"(employees|headcount|personnel)", re.I)),
    ("dividend", re.compile(r"dividend", re.I)),
    ("cash", re.compile(r"cash and cash equivalents", re.I)),
    ("hq", re.compile(r"(incorporated|headquarters|principal executive offices)", re.I)),
    ("operating", re.compile(r"(operating income|operating margin|gross margin)", re.I)),
    ("fiscal", re.compile(r"fiscal (year|20\d\d)", re.I)),
    ("segment", re.compile(r"(backlog|subscriptions|segment)", re.I)),
]

SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def candidates(data: bytes, filename: str, per_pattern: int = 2) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for block in parse_document(data, filename):
        if block.heading:
            continue
        for sent in SENT_SPLIT.split(block.text):
            sent = sent.strip()
            if not 40 <= len(sent) <= 320:
                continue
            for name, pat in PATTERNS:
                if pat.search(sent):
                    out.append((name, sent))
                    break
    seen: set[str] = set()
    counts: dict[str, int] = {}
    picked: list[tuple[str, str]] = []
    for name, sent in out:
        if sent in seen or counts.get(name, 0) >= per_pattern:
            continue
        seen.add(sent)
        counts[name] = counts.get(name, 0) + 1
        picked.append((name, sent))
    return picked


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "eval/corpus-manifest.json").read_text(encoding="utf-8"))
    tickers = set(sys.argv[1].split(",")) if len(sys.argv) > 1 else set()
    for doc in manifest["documents"]:
        if doc["kind"] != "edgar":
            continue
        if tickers and doc["ticker"] not in tickers:
            continue
        path = root / "data/edgar" / doc["edgar"]["filename"]
        if not path.exists():
            continue
        print(f"\n=== {doc['corpus_key']} {doc['ticker']} {doc['filed']} ===")
        for name, sent in candidates(path.read_bytes(), path.name):
            print(f"[{name}] {sent}")


if __name__ == "__main__":
    main()
