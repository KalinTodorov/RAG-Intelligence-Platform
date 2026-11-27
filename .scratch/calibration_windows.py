"""Scratch: exact context windows around key figures for adjudication. Read-only."""

import json
from pathlib import Path

draft = json.loads(Path("eval/calibration-draft.json").read_text(encoding="utf-8"))
by_id = {item["item_id"]: item for item in draft["items"]}

WINDOWS = {
    "ans-aapl-fy26-dividend": ["0.44", "April 9, 2026"],
    "ans-googl-fy24-first-dividend": [
        "initiat",
        "April 2024",
        "0.20",
        "Dividend Policy",
        "Dividend Program",
    ],
    "ans-jnj-fy24-dividends-per-share": ["4.70", "dividends declared"],
}

for item_id, needles in WINDOWS.items():
    text = " ".join(" ".join(p.split()) for p in by_id[item_id]["context"])
    print(f"## {item_id}")
    for needle in needles:
        start = 0
        count = 0
        while count < 3:
            idx = text.lower().find(needle.lower(), start)
            if idx < 0:
                break
            print(f"  [{needle}] ...{text[max(0, idx - 200) : idx + 250]}...")
            start = idx + len(needle)
            count += 1
        if count == 0:
            print(f"  [{needle}] ABSENT")
    print()
