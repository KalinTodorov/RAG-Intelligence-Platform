"""Scratch: targeted context searches for calibration adjudication. Read-only."""

import json
import re
from pathlib import Path

draft = json.loads(Path("eval/calibration-draft.json").read_text(encoding="utf-8"))
by_id = {item["item_id"]: item for item in draft["items"]}

SEARCHES = {
    "acl-retention-largest-award": ["1.5 million", "$1.5", "largest"],
    "ans-aapl-fy26-dividend": ["0.44", "April 23, 2026", "April 9, 2026"],
    "ans-amd-fy24-segments": ["reportable segments", "Data Center", "Embedded"],
    "ans-googl-fy24-first-dividend": ["dividend"],
    "ans-gs-fy25-net-revenues": ["41.45", "Net revenues were"],
    "ans-ibm-fy25-consulting": ["Consulting"],
    "ans-jnj-fy24-dividends-per-share": ["4.70", "4.91"],
    "ans-nvda-fy26-h20-charge": ["H20", "charge", "4.5"],
}

for item_id, needles in SEARCHES.items():
    item = by_id[item_id]
    print(f"## {item_id}")
    sentences = [
        s.strip()
        for passage in item["context"]
        for s in re.split(r"(?<=[.!?])\s+", passage)
        if s.strip()
    ]
    for needle in needles:
        hits = [s for s in sentences if needle.lower() in s.lower()]
        print(f"  [{needle}] {len(hits)} hits")
        for s in hits[:4]:
            print(f"    {s[:500]}")
    print()
