"""Pure EDGAR acquisition + bulk-proof logic for the scale corpus (ticket 10).

The scripts own all I/O; everything here is deterministic and unit-tested
without network: filing selection from the submissions API payload, archive
URL construction, the SEC fair-access rate cap, manifest resume decisions,
round-robin ordering so a partial download still spans every sector, and the
probe classification that decides the AC-1 "API never blocked" claim.
"""

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.documents import SUPPORTED_EXTENSIONS

# SEC fair-access guidance caps automated tools at 10 requests/s; the
# downloader defaults well below that and refuses anything above it.
SEC_MAX_REQUESTS_PER_S = 10.0
DEFAULT_REQUESTS_PER_S = 4.0

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"

# SEC requires a descriptive User-Agent with a contact. Their Akamai edge
# rejects versioned/parenthesized UAs and noreply.github.com addresses with
# 403 "Undeclared Automated Tool"; the plain "Name email@domain" shape passes
# (verified live). --contact or EDGAR_CONTACT overrides the address.
DEFAULT_CONTACT = "admin@rag-dd-platform.local"

# Long-listed large caps across sectors: each has enough 10-K history that a
# few filings per company reaches the 300+ target without recent IPOs.
DEFAULT_TICKERS: tuple[str, ...] = (
    "AAPL",
    "MSFT",
    "GOOGL",
    "AMZN",
    "META",
    "TSLA",
    "NVDA",
    "AVGO",
    "ORCL",
    "CRM",
    "ADBE",
    "INTC",
    "AMD",
    "QCOM",
    "CSCO",
    "IBM",
    "TXN",
    "INTU",
    "AMAT",
    "MU",
    "JPM",
    "BAC",
    "WFC",
    "C",
    "GS",
    "MS",
    "BLK",
    "SCHW",
    "AXP",
    "USB",
    "JNJ",
    "UNH",
    "LLY",
    "PFE",
    "MRK",
    "ABBV",
    "AMGN",
    "GILD",
    "BMY",
    "CVS",
    "DHR",
    "TMO",
    "ABT",
    "ISRG",
    "SYK",
    "BDX",
    "ZTS",
    "CI",
    "ELV",
    "MDT",
    "WMT",
    "HD",
    "COST",
    "LOW",
    "NKE",
    "SBUX",
    "MCD",
    "TGT",
    "TJX",
    "PG",
    "KO",
    "PEP",
    "PM",
    "MO",
    "MDLZ",
    "CL",
    "KMB",
    "GIS",
    "KHC",
    "STZ",
    "XOM",
    "CVX",
    "COP",
    "SLB",
    "EOG",
    "PSX",
    "MPC",
    "VLO",
    "OXY",
    "KMI",
    "CAT",
    "DE",
    "HON",
    "UPS",
    "RTX",
    "LMT",
    "BA",
    "GE",
    "EMR",
    "ETN",
    "UNP",
    "CSX",
    "NSC",
    "F",
    "GM",
    "DAL",
    "UAL",
    "LUV",
    "FDX",
    "GD",
    "T",
    "VZ",
    "TMUS",
    "CMCSA",
    "DIS",
    "NFLX",
    "CHTR",
    "EA",
    "TTWO",
    "OMC",
    "LIN",
    "APD",
    "SHW",
    "ECL",
    "DD",
    "DOW",
    "LYB",
    "PPG",
    "NEM",
    "FCX",
    "NEE",
    "DUK",
    "SO",
    "D",
    "AEP",
    "EXC",
    "SRE",
    "XEL",
    "WEC",
    "ED",
    "AMT",
    "PLD",
    "CCI",
    "EQIX",
    "SPG",
    "O",
    "PSA",
    "WELL",
    "DLR",
    "AVB",
    "BRK-B",
    "MCO",
    "SPGI",
    "ICE",
    "CME",
    "MSCI",
    "FIS",
    "FISV",
    "GPN",
    "PAYX",
)


def build_user_agent(contact: str = DEFAULT_CONTACT) -> str:
    contact = contact.strip()
    if not contact:
        raise ValueError("EDGAR etiquette requires a contact in the User-Agent")
    return f"RAG DD Platform Research {contact}"


class RateLimiter:
    """Request-spacing gate: never more than requests_per_s starts per second.

    Clock and sleep are injected so tests prove the spacing without waiting.
    """

    def __init__(
        self,
        requests_per_s: float = DEFAULT_REQUESTS_PER_S,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not 0 < requests_per_s <= SEC_MAX_REQUESTS_PER_S:
            raise ValueError(
                f"rate must be in (0, {SEC_MAX_REQUESTS_PER_S}] requests/s (SEC fair access)"
            )
        self._interval = 1.0 / requests_per_s
        self._clock = clock
        self._sleep = sleep
        self._next_at = clock()

    def acquire(self) -> None:
        now = self._clock()
        if now < self._next_at:
            self._sleep(self._next_at - now)
            now = self._clock()
        self._next_at = max(now, self._next_at) + self._interval


@dataclass(frozen=True)
class Filing:
    cik: int
    accession: str
    form: str
    filed: str
    primary_document: str

    @property
    def url(self) -> str:
        return ARCHIVES_URL.format(
            cik=self.cik,
            accession=self.accession.replace("-", ""),
            document=self.primary_document,
        )


def select_filings(submissions: dict[str, Any], *, limit: int) -> list[Filing]:
    """Newest-first 10-Ks from the submissions payload's parallel arrays.

    Only 10-Ks with a primary document the upload path accepts; the
    submissions API already orders recent filings newest first. The arrays
    are parallel by contract — a misaligned payload fails loud (strict zip),
    never silently truncates the selection.
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")
    recent = submissions.get("filings", {}).get("recent", {})
    selected: list[Filing] = []
    for accession, form, filed, document in zip(
        recent.get("accessionNumber", []),
        recent.get("form", []),
        recent.get("filingDate", []),
        recent.get("primaryDocument", []),
        strict=True,
    ):
        if form != "10-K" or not document:
            continue
        if Path(document).suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        selected.append(
            Filing(
                cik=int(submissions["cik"]),
                accession=accession,
                form=form,
                filed=filed,
                primary_document=document,
            )
        )
        if len(selected) >= limit:
            break
    return selected


def interleave_filings(by_company: list[list[Filing]]) -> list[Filing]:
    """Round-robin across companies: rank 0 of every company, then rank 1, ...

    A download that stops at the target count still covers every sector
    instead of exhausting the first companies in the ticker list.
    """
    ordered: list[Filing] = []
    for rank in range(max((len(filings) for filings in by_company), default=0)):
        for filings in by_company:
            if rank < len(filings):
                ordered.append(filings[rank])
    return ordered


def ticker_cik_map(payload: dict[str, Any]) -> dict[str, int]:
    """company_tickers.json rows -> {ticker: cik}."""
    return {row["ticker"]: int(row["cik_str"]) for row in payload.values()}


@dataclass(frozen=True)
class ManifestEntry:
    """One acquired filing: everything the freeze ticket (11) needs to pin
    the corpus — identity, source URL, local path, and content hash."""

    ticker: str
    cik: int
    accession: str
    form: str
    filed: str
    url: str
    filename: str
    sha256: str
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ManifestEntry":
        return cls(**data)


def needs_download(entry: ManifestEntry | None, current_sha256: str | None) -> bool:
    """Resume rule: a filing is complete only when the manifest knows it AND
    the bytes on disk still hash to the recorded value."""
    return entry is None or current_sha256 is None or entry.sha256 != current_sha256


def parse_manifest(payload: dict[str, Any]) -> dict[str, ManifestEntry]:
    """Manifest JSON shape -> typed entries, keyed by accession."""
    return {accession: ManifestEntry.from_dict(entry) for accession, entry in payload.items()}


def latency_percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[int(q * (len(ordered) - 1))]


def is_blocked(record: dict[str, Any], max_latency_ms: float) -> bool:
    """The AC-1 classification: a probe is blocked if it errored, returned
    non-200, or exceeded the latency budget."""
    return record["error"] is not None or record["status"] != 200 or record["ms"] > max_latency_ms


def latency_summary(values: list[float]) -> dict[str, Any]:
    """count/min/p50/p95/max (nearest-rank percentiles); None when empty.

    Shared by the probe report and the NFR-5 upload-latency baseline.
    """
    if not values:
        return {"count": 0, "min_ms": None, "p50_ms": None, "p95_ms": None, "max_ms": None}
    return {
        "count": len(values),
        "min_ms": min(values),
        "p50_ms": latency_percentile(values, 0.50),
        "p95_ms": latency_percentile(values, 0.95),
        "max_ms": max(values),
    }


def _endpoint_budgets(
    max_latency_ms: float, query_max_latency_ms: float | None
) -> dict[str, float]:
    return {
        "healthz": max_latency_ms,
        "list": max_latency_ms,
        "jobs": max_latency_ms,
        "query": query_max_latency_ms if query_max_latency_ms is not None else max_latency_ms,
    }


def probe_stats(
    records: list[dict[str, Any]],
    max_latency_ms: float,
    *,
    query_max_latency_ms: float | None = None,
) -> dict[str, Any]:
    """Per-endpoint probe summary for the bulk-ingestion report.

    The query probe (ticket 16, AC-1 through the query path) gets its own
    budget: a real query runs embed + retrieve + generate + verify and takes
    seconds, so the cheap-endpoint budget would classify every healthy query
    as blocked. Without an explicit query budget the common one applies.
    """
    by_endpoint: dict[str, Any] = {}
    blocked_total = 0
    for endpoint, budget in _endpoint_budgets(max_latency_ms, query_max_latency_ms).items():
        hits = [r for r in records if r["endpoint"] == endpoint]
        latencies = [r["ms"] for r in hits]
        blocked = sum(1 for r in hits if is_blocked(r, budget))
        blocked_total += blocked
        by_endpoint[endpoint] = {**latency_summary(latencies), "blocked": blocked}
    return {"by_endpoint": by_endpoint, "blocked_total": blocked_total}


def blocked_records(
    records: list[dict[str, Any]],
    max_latency_ms: float,
    *,
    query_max_latency_ms: float | None = None,
) -> list[dict[str, Any]]:
    """The blocked probe records themselves, in original order.

    The report keeps these so the evidence is self-contained: a tail event
    can be examined (status, error, latency) without the raw probe log.
    """
    budgets = _endpoint_budgets(max_latency_ms, query_max_latency_ms)
    # An unrecognized endpoint falls back to the common budget — never silently
    # dropped from the evidence.
    return [r for r in records if is_blocked(r, budgets.get(r["endpoint"], max_latency_ms))]


def query_outcomes(records: list[dict[str, Any]]) -> dict[str, int]:
    """Query-probe outcomes: answered / abstained / failed.

    Both answered and abstained are healthy query-path outcomes (abstention
    is a first-class response, not an error); failed covers transport errors,
    non-200s, and a 200 whose body carried no readable abstained flag.
    """
    counts = {"answered": 0, "abstained": 0, "failed": 0}
    for record in records:
        if record["endpoint"] != "query":
            continue
        healthy = record["error"] is None and record["status"] == 200
        if healthy and record.get("abstained") is False:
            counts["answered"] += 1
        elif healthy and record.get("abstained") is True:
            counts["abstained"] += 1
        else:
            counts["failed"] += 1
    return counts
