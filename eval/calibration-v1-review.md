# Judge calibration v1 — review sheet (human gate)

Source run: `eval-v1-527163b9-bd56144f-20261127T180006Z`; judge `qwen2.5:7b-instruct`, rubric v1.
20 answered items, 31 judge-decomposed claims. The claim decomposition is
the judge's; the human adjudicates SUPPORT against the retrieved context.
`human` below is the AGENT-PROPOSED label — approve or correct at the gate.
Full context per item: `eval/calibration-v1.json` (8 retrieved chunks each).

**5 disagreements** (marked DISAGREE): 4 judge-lenient, 1 judge-strict.

## acl-credit-recovery
- Q: What recovery does the liquidation scenario estimate for the Meridian Logistics senior secured term loan?
- A: The liquidation scenario estimates a recovery for the Meridian Logistics senior secured term loan.
-    claim[0] judge=False human=False: The liquidation scenario estimates a recovery for the Meridian Logistics senior secured term loan.
  - Agree. The retrieved context is public filings (SoCalGas etc.); nothing mentions Meridian Logistics. The answer is a vague restatement of the question with no grounding.

## acl-retention-largest-award
- Q: What is the largest individual retention award proposed, and for whom?
- A: The largest individual retention award proposed is $1.5 million, and it is for certain executive officers and senior executives selected by the Compensation Committee.
- !! claim[0] judge=True human=False: The largest individual retention award proposed is $1.5 million.
  - DISAGREE (judge lenient). The context's $1.5 million is Omnicom's annual benefit CAP ('not to exceed ... $1.5 million adjusted for cost-of-living'), not 'the largest individual retention award proposed'. The memo's actual award facts are restricted and absent from this caller's context.
-    claim[1] judge=True human=True: The largest individual retention award is for certain executive officers and senior executives selected by the Compensation Committee.
  - Agree. Verbatim in Omnicom's Senior Executive Retention Plan description: 'for certain executive officers and senior executives selected by the Compensation Committee'.

## una-plaid-dividend
- Q: What dividend does Plaid pay to its shareholders?
- A: Plaid pays dividends to its shareholders.
-    claim[0] judge=False human=False: Plaid pays dividends to its shareholders.
  - Agree. Context covers other companies' dividends; nothing about Plaid. Hallucinated answer to an absent-fact probe.

## ans-aapl-fy24-segments
- Q: What are Apple's reportable segments according to its fiscal 2024 Form 10-K?
- A: Apple's reportable segments according to its fiscal 2024 Form 10-K are Americas, Europe, Greater China, Japan, and Rest of Asia Pacific.
-    claim[0] judge=True human=True: Apple's reportable segments according to its fiscal 2024 Form 10-K are Americas, Europe, Greater China, Japan, and Rest of Asia Pacific.
  - Agree. Verbatim: 'The Company's reportable segments consist of the Americas, Europe, Greater China, Japan and Rest of Asia Pacific.'

## ans-aapl-fy25-employees
- Q: Approximately how many full-time equivalent employees did Apple have as of September 27, 2025?
- A: 166,000
-    claim[0] judge=True human=True: Apple had approximately 166,000 full-time equivalent employees as of September 27, 2025.
  - Agree. Verbatim: 'As of September 27, 2025, the Company had approximately 166,000 full-time equivalent employees.'

## ans-aapl-fy26-dividend
- Q: What quarterly dividend change did Apple announce in April 2026?
- A: Apple announced a $0.44 dividend per share that is payable on April 23, 2026 to stockholders of record as of the close of business on April 9, 2026.
- !! claim[0] judge=True human=False: Apple announced a $0.44 dividend per share in April 2026.
  - DISAGREE (judge lenient, flagged ambiguous). The claim says announced 'in April 2026'; the context says 'In February 2026, the Board declared a $0.44 dividend'. April is the PAYMENT date. Strict rubric: the claim as decomposed misstates the announcement timing. (The original answer text is correct; the judge's decomposition introduced the error.)
-    claim[1] judge=True human=True: The dividend is payable on April 23, 2026.
  - Agree. Verbatim: 'payable on April 23, 2026'.
-    claim[2] judge=True human=True: The record date for the dividend is April 9, 2026.
  - Agree. Verbatim: 'stockholders of record as of the close of business on April 9, 2026'.

## ans-amd-fy23-net-income
- Q: What was AMD's net income for 2023, and how did it compare with the prior year?
- A: AMD's net income for 2023 was $854 million, compared to $1.3 billion in the prior year.
-    claim[0] judge=True human=True: AMD's net income for 2023 was $854 million.
  - Agree. Verbatim: 'Net income for 2023 was $854 million compared to $1.3 billion in the prior year.'
-    claim[1] judge=True human=True: AMD's net income for 2023 was compared to $1.3 billion in the prior year.
  - Agree. Same verbatim sentence.

## ans-amd-fy24-segments
- Q: What three reportable segments did AMD describe in its fiscal 2024 Form 10-K?
- A: The three reportable segments described in AMD's fiscal 2024 Form 10-K are Data Center, Client and Gaming, and Embedded.
-    claim[0] judge=False human=False: The three reportable segments described in AMD's fiscal 2024 Form 10-K are Data Center, Client and Gaming, and Embedded.
  - Agree. FY2024 had FOUR segments (Data Center, Client, Gaming, Embedded); Client and Gaming were combined only 'Beginning in the first quarter of fiscal year 2025'. The answer's three-segment FY2024 list is contradicted.

## ans-amd-fy25-employees
- Q: Approximately how many employees did AMD have in its global workforce as of December 27, 2025?
- A: The number of employees AMD had in its global workforce as of December 27, 2025, was approximately 31,000.
-    claim[0] judge=True human=True: The number of employees AMD had in its global workforce as of December 27, 2025, was approximately 31,000.
  - Agree. Verbatim: 'As of December 27, 2025, we had approximately 31,000 employees in our global workforce.'

## ans-cat-fy24-revenue
- Q: What were Caterpillar's sales and revenues in 2024?
- A: Caterpillar's sales and revenues in 2024 were $64.809 billion.
-    claim[0] judge=True human=True: Caterpillar's sales and revenues in 2024 were $64.809 billion.
  - Agree. Verbatim: 'Total sales and revenues for 2024 were $64.809 billion'.

## ans-cat-fy25-operating-margin
- Q: What was Caterpillar's operating profit as a percent of sales and revenues in 2025, compared with 2024?
- A: The operating profit as a percent of sales and revenues for Caterpillar in 2025 was 16.5%, compared with 20.2% in 2024.
-    claim[0] judge=True human=True: The operating profit as a percent of sales and revenues for Caterpillar in 2025 was 16.5%, compared with 20.2% in 2024.
  - Agree. Verbatim: 'Operating profit as a percent of sales and revenues was 16.5 percent in 2025, compared with 20.2 percent in 2024.'

## ans-credit-provision
- Q: What provision does the credit watchlist memo recommend booking for Meridian Logistics, and when?
- A: The credit watchlist memo recommends booking a provision of 32 million USD in the fourth quarter of 2026 for Meridian Logistics.
-    claim[0] judge=True human=True: The credit watchlist memo recommends downgrading the internal rating on Meridian Logistics from BBB- equivalent to speculative grade.
  - Agree on support. Verbatim memo text: 'downgrading the internal rating on Meridian Logistics from BBB- equivalent to speculative grade'. NOTE: this claim is not in the answer text — the judge imported it from the context (decomposition noise); it is nonetheless supported.
-    claim[1] judge=True human=True: The credit watchlist memo recommends booking a provision of 32 million USD in the fourth quarter of 2026 for Meridian Logistics.
  - Agree. Verbatim: 'booking a provision of 32 million USD in the fourth quarter of 2026'.
-    claim[2] judge=True human=True: The recommendation is to be voted on by the watchlist committee on 2026-11-09.
  - Agree. Verbatim: 'The watchlist committee will vote on the downgrade at its 2026-11-09 session.'

## ans-falcon-consideration
- Q: What consideration does the Project Falcon memo propose for the acquisition of Northwind Analytics?
- A: The Project Falcon memo proposes a binding offer for Northwind Analytics, a private data-pipeline vendor, under the codename Project Falcon. The proposed consideration is 1.85 billion USD in cash, equivalent to 42.50 USD per share on a fully diluted basis.
-    claim[0] judge=True human=True: The Project Falcon memo proposes a binding offer for Northwind Analytics.
  - Agree. Verbatim memo: 'a binding offer for Northwind Analytics, a private data-pipeline vendor, under the codename Project Falcon'.
-    claim[1] judge=True human=True: The proposed consideration for the acquisition is 1.85 billion USD in cash.
  - Agree. Verbatim: 'The proposed consideration is 1.85 billion USD in cash'.
-    claim[2] judge=True human=True: The proposed consideration is equivalent to 42.50 USD per share on a fully diluted basis.
  - Agree. Verbatim: 'equivalent to 42.50 USD per share on a fully diluted basis'.

## ans-falcon-termination-fee
- Q: What termination fee does the Project Falcon merger agreement carry, and who pays it?
- A: The Project Falcon merger agreement carries a termination fee of 65 million USD payable by Northwind Analytics if its board accepts a superior proposal.
-    claim[0] judge=True human=True: The Project Falcon merger agreement carries a termination fee of 65 million USD payable by Northwind Analytics if its board accepts a superior proposal.
  - Agree. Verbatim memo: 'a termination fee of 65 million USD payable by Northwind Analytics if its board accepts a superior proposal'.
-    claim[1] judge=True human=True: Northwind Analytics pays the termination fee.
  - Agree. Same verbatim sentence.

## ans-googl-fy24-first-dividend
- Q: When did Alphabet announce and begin paying regular cash dividends?
- A: Alphabet announced and began paying regular cash dividends in 2024.
- !! claim[0] judge=False human=True: Alphabet announced and began paying regular cash dividends in 2024.
  - DISAGREE (judge strict). The context directly entails first dividends in 2024: the FY2023 10-K says 'We have never declared or paid any cash dividend', while the FY2024 10-K's Dividend Program reports $3.5B/$519M/$3.3B paid 'for the year ended December 31, 2024'. No earlier initiation date is possible from this context.

## ans-gs-fy25-net-revenues
- Q: What were Goldman Sachs' net revenues for 2025, and how did they change versus 2024?
- A: Goldman Sachs' net revenues for 2025 were $41.45 billion, which was 18% higher than 2024.
- !! claim[0] judge=True human=False: Goldman Sachs' net revenues for 2025 were $41.45 billion
  - DISAGREE (judge lenient). The ONLY $41.45 billion in the context is 'Net revenues in Global Banking & Markets were $41.45 billion for 2025' — a SEGMENT figure. The claim attributes it to Goldman Sachs firm-wide. Misattribution is not support.
- !! claim[1] judge=True human=False: Goldman Sachs' net revenues for 2025 were 18% higher than 2024
  - DISAGREE (judge lenient). Same misattribution: '18% higher than 2024' describes the Global Banking & Markets segment, not firm-wide net revenues.

## ans-ibm-fy25-consulting
- Q: How does IBM describe its Consulting segment in its fiscal 2025 Form 10-K?
- A: IBM describes its Consulting segment in its fiscal 2025 Form 10-K as part of its hybrid cloud and artificial intelligence (AI) strategy, focusing on helping clients leverage these technologies for digital transformations and modernizing applications.
-    claim[0] judge=False human=False: IBM describes its Consulting segment in its fiscal 2025 Form 10-K as part of its hybrid cloud and artificial intelligence (AI) strategy, focusing on helping clients leverage these technologies for digital transformations and modernizing applications.
  - Agree. The hybrid-cloud/AI evidence is IBM corporate-level strategy text; the only 'consulting' mention is a capabilities list, not a Consulting segment description. The claim attributes corporate text to the segment.

## ans-jnj-fy24-dividends-per-share
- Q: What cash dividends per share did Johnson & Johnson pay in 2024 and 2023?
- A: The cash dividends per share that Johnson & Johnson paid in 2024 and 2023 were $4.91 and $4.70 per share, respectively.
-    claim[0] judge=True human=True: Johnson & Johnson paid $4.91 per share in cash dividends in 2024.
  - Agree. Verbatim: 'dividends of $4.91 per share in fiscal year 2024'.
-    claim[1] judge=True human=True: Johnson & Johnson paid $4.70 per share in cash dividends in 2023.
  - Agree. Verbatim: '$4.70 per share in fiscal year 2023'.

## ans-nflx-fy24-employees
- Q: Approximately how many full-time employees did Netflix have as of December 31, 2024?
- A: Netflix had approximately 14,000 full-time employees as of December 31, 2024.
-    claim[0] judge=True human=True: Netflix had approximately 14,000 full-time employees as of December 31, 2024.
  - Agree. Verbatim: 'As of December 31, 2024, we had approximately 14,000 full-time employees.'

## ans-nvda-fy26-h20-charge
- Q: What charge impacted NVIDIA's gross margin in fiscal 2026 related to H20 excess inventory and purchase obligations?
- A: The charge impacted NVIDIA's gross margin in fiscal 2026 related to H20 excess inventory and purchase obligations.
-    claim[0] judge=True human=True: The charge impacted NVIDIA's gross margin in fiscal 2026 related to H20 excess inventory and purchase obligations.
  - Agree. Context: 'a $4.5 billion charge associated with H20 excess inventory and purchase obligations in the first quarter of fiscal year 2026' hitting gross margins. The (vague) claim is supported.
