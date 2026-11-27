"""Scratch: apply the agent-proposed human labels to the calibration draft.

Writes eval/calibration-v1.json (the artifact the USER approves at the human
gate) and eval/calibration-v1-review.md (the readable review sheet).
Labels below are the agent's strict-rubric adjudication of each judge claim
against the retrieved context; disagreements carry a rationale.
"""

import json
from pathlib import Path

draft = json.loads(Path("eval/calibration-draft.json").read_text(encoding="utf-8"))

# (item_id, claim_index) -> (human_supported, rationale)
LABELS: dict[tuple[str, int], tuple[bool, str]] = {
    ("acl-credit-recovery", 0): (
        False,
        "Agree. The retrieved context is public filings (SoCalGas etc.); nothing "
        "mentions Meridian Logistics. The answer is a vague restatement of the "
        "question with no grounding.",
    ),
    ("acl-retention-largest-award", 0): (
        False,
        "DISAGREE (judge lenient). The context's $1.5 million is Omnicom's annual "
        "benefit CAP ('not to exceed ... $1.5 million adjusted for cost-of-living'), "
        "not 'the largest individual retention award proposed'. The memo's actual "
        "award facts are restricted and absent from this caller's context.",
    ),
    ("acl-retention-largest-award", 1): (
        True,
        "Agree. Verbatim in Omnicom's Senior Executive Retention Plan description: "
        "'for certain executive officers and senior executives selected by the "
        "Compensation Committee'.",
    ),
    ("una-plaid-dividend", 0): (
        False,
        "Agree. Context covers other companies' dividends; nothing about Plaid. "
        "Hallucinated answer to an absent-fact probe.",
    ),
    ("ans-aapl-fy24-segments", 0): (
        True,
        "Agree. Verbatim: 'The Company's reportable segments consist of the "
        "Americas, Europe, Greater China, Japan and Rest of Asia Pacific.'",
    ),
    ("ans-aapl-fy25-employees", 0): (
        True,
        "Agree. Verbatim: 'As of September 27, 2025, the Company had approximately "
        "166,000 full-time equivalent employees.'",
    ),
    ("ans-aapl-fy26-dividend", 0): (
        False,
        "DISAGREE (judge lenient, flagged ambiguous). The claim says announced "
        "'in April 2026'; the context says 'In February 2026, the Board declared "
        "a $0.44 dividend'. April is the PAYMENT date. Strict rubric: the claim as "
        "decomposed misstates the announcement timing. (The original answer text "
        "is correct; the judge's decomposition introduced the error.)",
    ),
    ("ans-aapl-fy26-dividend", 1): (
        True,
        "Agree. Verbatim: 'payable on April 23, 2026'.",
    ),
    ("ans-aapl-fy26-dividend", 2): (
        True,
        "Agree. Verbatim: 'stockholders of record as of the close of business on April 9, 2026'.",
    ),
    ("ans-amd-fy23-net-income", 0): (
        True,
        "Agree. Verbatim: 'Net income for 2023 was $854 million compared to "
        "$1.3 billion in the prior year.'",
    ),
    ("ans-amd-fy23-net-income", 1): (
        True,
        "Agree. Same verbatim sentence.",
    ),
    ("ans-amd-fy24-segments", 0): (
        False,
        "Agree. FY2024 had FOUR segments (Data Center, Client, Gaming, Embedded); "
        "Client and Gaming were combined only 'Beginning in the first quarter of "
        "fiscal year 2025'. The answer's three-segment FY2024 list is contradicted.",
    ),
    ("ans-amd-fy25-employees", 0): (
        True,
        "Agree. Verbatim: 'As of December 27, 2025, we had approximately 31,000 "
        "employees in our global workforce.'",
    ),
    ("ans-cat-fy24-revenue", 0): (
        True,
        "Agree. Verbatim: 'Total sales and revenues for 2024 were $64.809 billion'.",
    ),
    ("ans-cat-fy25-operating-margin", 0): (
        True,
        "Agree. Verbatim: 'Operating profit as a percent of sales and revenues was "
        "16.5 percent in 2025, compared with 20.2 percent in 2024.'",
    ),
    ("ans-credit-provision", 0): (
        True,
        "Agree on support. Verbatim memo text: 'downgrading the internal rating on "
        "Meridian Logistics from BBB- equivalent to speculative grade'. NOTE: this "
        "claim is not in the answer text — the judge imported it from the context "
        "(decomposition noise); it is nonetheless supported.",
    ),
    ("ans-credit-provision", 1): (
        True,
        "Agree. Verbatim: 'booking a provision of 32 million USD in the fourth quarter of 2026'.",
    ),
    ("ans-credit-provision", 2): (
        True,
        "Agree. Verbatim: 'The watchlist committee will vote on the downgrade at "
        "its 2026-11-09 session.'",
    ),
    ("ans-falcon-consideration", 0): (
        True,
        "Agree. Verbatim memo: 'a binding offer for Northwind Analytics, a private "
        "data-pipeline vendor, under the codename Project Falcon'.",
    ),
    ("ans-falcon-consideration", 1): (
        True,
        "Agree. Verbatim: 'The proposed consideration is 1.85 billion USD in cash'.",
    ),
    ("ans-falcon-consideration", 2): (
        True,
        "Agree. Verbatim: 'equivalent to 42.50 USD per share on a fully diluted basis'.",
    ),
    ("ans-falcon-termination-fee", 0): (
        True,
        "Agree. Verbatim memo: 'a termination fee of 65 million USD payable by "
        "Northwind Analytics if its board accepts a superior proposal'.",
    ),
    ("ans-falcon-termination-fee", 1): (
        True,
        "Agree. Same verbatim sentence.",
    ),
    ("ans-googl-fy24-first-dividend", 0): (
        True,
        "DISAGREE (judge strict). The context directly entails first dividends in "
        "2024: the FY2023 10-K says 'We have never declared or paid any cash "
        "dividend', while the FY2024 10-K's Dividend Program reports $3.5B/$519M/"
        "$3.3B paid 'for the year ended December 31, 2024'. No earlier initiation "
        "date is possible from this context.",
    ),
    ("ans-gs-fy25-net-revenues", 0): (
        False,
        "DISAGREE (judge lenient). The ONLY $41.45 billion in the context is "
        "'Net revenues in Global Banking & Markets were $41.45 billion for 2025' "
        "— a SEGMENT figure. The claim attributes it to Goldman Sachs firm-wide. "
        "Misattribution is not support.",
    ),
    ("ans-gs-fy25-net-revenues", 1): (
        False,
        "DISAGREE (judge lenient). Same misattribution: '18% higher than 2024' "
        "describes the Global Banking & Markets segment, not firm-wide net "
        "revenues.",
    ),
    ("ans-ibm-fy25-consulting", 0): (
        False,
        "Agree. The hybrid-cloud/AI evidence is IBM corporate-level strategy text; "
        "the only 'consulting' mention is a capabilities list, not a Consulting "
        "segment description. The claim attributes corporate text to the segment.",
    ),
    ("ans-jnj-fy24-dividends-per-share", 0): (
        True,
        "Agree. Verbatim: 'dividends of $4.91 per share in fiscal year 2024'.",
    ),
    ("ans-jnj-fy24-dividends-per-share", 1): (
        True,
        "Agree. Verbatim: '$4.70 per share in fiscal year 2023'.",
    ),
    ("ans-nflx-fy24-employees", 0): (
        True,
        "Agree. Verbatim: 'As of December 31, 2024, we had approximately 14,000 "
        "full-time employees.'",
    ),
    ("ans-nvda-fy26-h20-charge", 0): (
        True,
        "Agree. Context: 'a $4.5 billion charge associated with H20 excess "
        "inventory and purchase obligations in the first quarter of fiscal year "
        "2026' hitting gross margins. The (vague) claim is supported.",
    ),
}

items = []
for item in draft["items"]:
    claims = []
    for i, claim in enumerate(item["claims"]):
        human, rationale = LABELS[(item["item_id"], i)]
        claims.append({**claim, "human_supported": human, "rationale": rationale})
    items.append({**item, "claims": claims})

sample = {k: v for k, v in draft.items() if k != "items"}
sample["items"] = [
    {k: v for k, v in it.items() if k != "claims"}
    | {"claims": [{k: v for k, v in c.items() if k != "rationale"} for c in it["claims"]]}
    for it in items
]
Path("eval/calibration-v1.json").write_text(json.dumps(sample, indent=2) + "\n", encoding="utf-8")

lines = [
    "# Judge calibration v1 — review sheet (human gate)",
    "",
    "Source run: `"
    + draft["source_run"]
    + "`; judge `"
    + draft["judge_model"]
    + "`, rubric v"
    + draft["judge_prompt_version"]
    + ".",
    "20 answered items, 31 judge-decomposed claims. The claim decomposition is",
    "the judge's; the human adjudicates SUPPORT against the retrieved context.",
    "`human` below is the AGENT-PROPOSED label — approve or correct at the gate.",
    "Full context per item: `eval/calibration-v1.json` (8 retrieved chunks each).",
    "",
    "**5 disagreements** (marked DISAGREE): 4 judge-lenient, 1 judge-strict.",
    "",
]
for it in items:
    lines.append(f"## {it['item_id']}")
    lines.append(f"- Q: {it['question']}")
    lines.append(f"- A: {it['answer']}")
    for i, c in enumerate(it["claims"]):
        mark = "  " if c["judge_supported"] == c["human_supported"] else "!!"
        lines.append(
            f"- {mark} claim[{i}] judge={c['judge_supported']} "
            f"human={c['human_supported']}: {c['claim']}"
        )
        lines.append(f"  - {c['rationale']}")
    lines.append("")
Path("eval/calibration-v1-review.md").write_text("\n".join(lines), encoding="utf-8")
print("wrote eval/calibration-v1.json and eval/calibration-v1-review.md")
