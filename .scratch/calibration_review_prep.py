"""Scratch: compact evidence view of the calibration draft for agent review.

For each claim, prints the context sentences with the highest content-keyword
overlap (the candidate evidence), so support verdicts can be adjudicated
without reading all 495 KB of context. Read-only.
"""

import json
import re
from pathlib import Path

from app.providers import content_keywords

draft = json.loads(Path("eval/calibration-draft.json").read_text(encoding="utf-8"))
lines: list[str] = []
for item in draft["items"]:
    lines.append(f"## {item['item_id']}")
    lines.append(f"Q: {item['question']}")
    lines.append(f"A: {item['answer']}")
    sentences = [
        s.strip()
        for passage in item["context"]
        for s in re.split(r"(?<=[.!?])\s+", passage)
        if s.strip()
    ]
    for i, claim in enumerate(item["claims"]):
        keywords = content_keywords(claim["claim"])
        ranked = sorted(
            sentences,
            key=lambda s: len(keywords & content_keywords(s)),
            reverse=True,
        )
        best = ranked[0] if ranked else ""
        overlap = len(keywords & content_keywords(best))
        lines.append(
            f"  claim[{i}] judge={claim['judge_supported']} "
            f"(best overlap {overlap}/{len(keywords)}): {claim['claim']}"
        )
        for s in ranked[:2]:
            if len(keywords & content_keywords(s)) > 0:
                lines.append(f"    ev: {s[:400]}")
        if overlap == 0:
            lines.append("    ev: NO KEYWORD OVERLAP — inspect full context")
    lines.append("")
Path(".scratch/calibration-review-prep.md").write_text("\n".join(lines), encoding="utf-8")
print(f"wrote .scratch/calibration-review-prep.md ({len(lines)} lines)")
