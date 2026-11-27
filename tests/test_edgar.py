"""Seam 3: pure EDGAR acquisition logic — no network, no I/O.

The downloader script owns all HTTP; these tests pin the etiquette rules
(User-Agent contact, SEC rate cap), filing selection, resume semantics, and
the round-robin ordering that keeps a partial corpus sector-diverse.
"""

import pytest

from app.edgar import (
    DEFAULT_CONTACT,
    SEC_MAX_REQUESTS_PER_S,
    Filing,
    ManifestEntry,
    RateLimiter,
    blocked_records,
    build_user_agent,
    interleave_filings,
    is_blocked,
    latency_percentile,
    latency_summary,
    needs_download,
    parse_manifest,
    probe_stats,
    query_outcomes,
    select_filings,
    ticker_cik_map,
)


def test_user_agent_identifies_project_and_contact() -> None:
    agent = build_user_agent()
    assert "RAG DD Platform" in agent
    assert DEFAULT_CONTACT in agent
    assert "you@example.com" in build_user_agent("you@example.com")
    # SEC's edge 403s versioned/parenthesized UAs: keep the plain Name email shape.
    assert "/" not in agent and "(" not in agent


@pytest.mark.parametrize("contact", ["", "   "])
def test_user_agent_requires_a_contact(contact: str) -> None:
    with pytest.raises(ValueError, match="contact"):
        build_user_agent(contact)


class FakeClock:
    """Monotonic clock that only advances when the limiter sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_rate_limiter_spaces_requests_at_the_configured_rate() -> None:
    fake = FakeClock()
    limiter = RateLimiter(4.0, clock=fake.clock, sleep=fake.sleep)
    for _ in range(5):
        limiter.acquire()
    # First request is immediate; the next four wait a quarter second each.
    assert fake.sleeps == [0.25, 0.25, 0.25, 0.25]
    assert fake.now == pytest.approx(1.0)


def test_rate_limiter_does_not_bank_idle_time() -> None:
    fake = FakeClock()
    limiter = RateLimiter(4.0, clock=fake.clock, sleep=fake.sleep)
    limiter.acquire()
    fake.now += 10.0  # long pause: the next request still starts immediately
    limiter.acquire()
    limiter.acquire()
    assert fake.sleeps == [0.25]


@pytest.mark.parametrize("rate", [0.0, -1.0, SEC_MAX_REQUESTS_PER_S + 0.1])
def test_rate_limiter_refuses_rates_outside_sec_fair_access(rate: float) -> None:
    with pytest.raises(ValueError, match="SEC fair access"):
        RateLimiter(rate)


def test_rate_limiter_accepts_the_sec_ceiling() -> None:
    fake = FakeClock()
    limiter = RateLimiter(SEC_MAX_REQUESTS_PER_S, clock=fake.clock, sleep=fake.sleep)
    limiter.acquire()
    limiter.acquire()
    assert fake.sleeps == [pytest.approx(0.1)]


def submissions_payload() -> dict:
    """Parallel arrays as the real submissions API returns them, newest first."""
    return {
        "cik": 320193,
        "filings": {
            "recent": {
                "accessionNumber": [
                    "0000320193-24-000123",
                    "0000320193-24-000081",
                    "0000320193-23-000106",
                    "0000320193-23-000064",
                    "0000320193-22-000108",
                ],
                "form": ["10-K", "8-K", "10-Q", "10-K", "10-K"],
                "filingDate": [
                    "2024-11-01",
                    "2024-08-02",
                    "2024-05-03",
                    "2023-11-03",
                    "2022-11-04",
                ],
                "primaryDocument": [
                    "aapl-20240928.htm",
                    "aapl-20240801.htm",
                    "aapl-20240330.htm",
                    "aapl-20230930.htm",
                    "",
                ],
            }
        },
    }


def test_select_filings_filters_form_and_keeps_newest_first() -> None:
    filings = select_filings(submissions_payload(), limit=8)
    assert [f.accession for f in filings] == [
        "0000320193-24-000123",
        "0000320193-23-000064",
    ]
    assert all(f.form == "10-K" for f in filings)
    assert filings[0].cik == 320193
    assert filings[0].filed == "2024-11-01"
    assert filings[0].primary_document == "aapl-20240928.htm"


def test_select_filings_honors_the_limit() -> None:
    assert len(select_filings(submissions_payload(), limit=1)) == 1


def test_select_filings_skips_documents_the_upload_path_rejects() -> None:
    payload = submissions_payload()
    payload["filings"]["recent"]["primaryDocument"][0] = "aapl-20240928.xml"
    filings = select_filings(payload, limit=8)
    assert [f.accession for f in filings] == ["0000320193-23-000064"]


def test_select_filings_on_empty_or_missing_recent() -> None:
    assert select_filings({"cik": 1, "filings": {"recent": {}}}, limit=5) == []
    assert select_filings({"cik": 1}, limit=5) == []


def test_select_filings_requires_positive_limit() -> None:
    with pytest.raises(ValueError, match="limit"):
        select_filings(submissions_payload(), limit=0)


def test_select_filings_fails_loud_on_misaligned_arrays() -> None:
    payload = submissions_payload()
    payload["filings"]["recent"]["filingDate"].pop()
    with pytest.raises(ValueError):
        select_filings(payload, limit=8)


def test_filing_url_strips_accession_dashes() -> None:
    filing = Filing(320193, "0000320193-24-000123", "10-K", "2024-11-01", "aapl-20240928.htm")
    assert filing.url == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm"
    )


def test_interleave_round_robins_across_companies() -> None:
    a = [Filing(1, "a1", "10-K", "2024", "x.htm"), Filing(1, "a2", "10-K", "2023", "x.htm")]
    b = [Filing(2, "b1", "10-K", "2024", "y.htm")]
    c = [Filing(3, "c1", "10-K", "2024", "z.htm"), Filing(3, "c2", "10-K", "2023", "z.htm")]
    ordered = interleave_filings([a, b, c])
    assert [f.accession for f in ordered] == ["a1", "b1", "c1", "a2", "c2"]
    assert interleave_filings([]) == []
    assert interleave_filings([[], []]) == []


def test_ticker_cik_map_reads_company_tickers_rows() -> None:
    payload = {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 789019, "ticker": "MSFT", "title": "Microsoft Corp"},
    }
    assert ticker_cik_map(payload) == {"AAPL": 320193, "MSFT": 789019}


def manifest_entry() -> ManifestEntry:
    return ManifestEntry(
        ticker="AAPL",
        cik=320193,
        accession="0000320193-24-000123",
        form="10-K",
        filed="2024-11-01",
        url="https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl.htm",
        filename="filings/0000320193-24-000123-aapl.htm",
        sha256="a" * 64,
        size_bytes=1_503_896,
    )


def test_manifest_entry_round_trips_through_json_shape() -> None:
    entry = manifest_entry()
    assert ManifestEntry.from_dict(entry.to_dict()) == entry


@pytest.mark.parametrize(
    ("entry", "current_hash", "expected"),
    [
        (None, None, True),  # never downloaded
        (None, "a" * 64, True),  # file without a manifest record is untrusted
        (manifest_entry(), None, True),  # recorded but missing on disk
        (manifest_entry(), "b" * 64, True),  # bytes changed since the record
        (manifest_entry(), "a" * 64, False),  # verified complete
    ],
)
def test_resume_requires_manifest_record_and_matching_bytes(
    entry: ManifestEntry | None, current_hash: str | None, expected: bool
) -> None:
    assert needs_download(entry, current_hash) is expected


def test_parse_manifest_keys_entries_by_accession() -> None:
    entry = manifest_entry()
    parsed = parse_manifest({entry.accession: entry.to_dict()})
    assert parsed == {entry.accession: entry}
    assert parse_manifest({}) == {}


def test_latency_percentile_orders_before_selecting() -> None:
    assert latency_percentile([300.0, 100.0, 200.0], 0.5) == 200.0
    assert latency_percentile([100.0, 200.0, 300.0], 0.0) == 100.0
    assert latency_percentile([100.0, 200.0, 300.0], 1.0) == 300.0


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"error": None, "status": 200, "ms": 100.0}, False),
        ({"error": "ReadTimeout", "status": None, "ms": 10_000.0}, True),
        ({"error": None, "status": 503, "ms": 10.0}, True),
        ({"error": None, "status": 200, "ms": 5000.1}, True),
        ({"error": None, "status": 200, "ms": 5000.0}, False),  # at budget, not over
    ],
)
def test_blocked_classification(record: dict, expected: bool) -> None:
    assert is_blocked(record, 5000.0) is expected


def test_probe_stats_aggregates_per_endpoint() -> None:
    records = [
        {"endpoint": "healthz", "error": None, "status": 200, "ms": 10.0},
        {"endpoint": "healthz", "error": None, "status": 200, "ms": 30.0},
        {"endpoint": "list", "error": None, "status": 200, "ms": 6000.0},  # over budget
        {"endpoint": "jobs", "error": "ReadTimeout", "status": None, "ms": 10_000.0},
    ]
    stats = probe_stats(records, 5000.0)
    assert stats["blocked_total"] == 2
    assert stats["by_endpoint"]["healthz"] == {
        "count": 2,
        "blocked": 0,
        "min_ms": 10.0,
        "p50_ms": 10.0,
        "p95_ms": 10.0,  # nearest-rank: int(0.95 * (n - 1)) = 0 for n=2
        "max_ms": 30.0,
    }
    assert stats["by_endpoint"]["list"]["blocked"] == 1
    assert stats["by_endpoint"]["jobs"]["blocked"] == 1


def test_probe_stats_on_empty_records() -> None:
    stats = probe_stats([], 5000.0)
    assert stats["blocked_total"] == 0
    assert stats["by_endpoint"]["healthz"]["count"] == 0
    assert stats["by_endpoint"]["healthz"]["p95_ms"] is None


def test_latency_summary_percentiles_and_empty() -> None:
    assert latency_summary([300.0, 100.0, 200.0]) == {
        "count": 3,
        "min_ms": 100.0,
        "p50_ms": 200.0,
        "p95_ms": 200.0,  # nearest-rank: int(0.95 * (n - 1)) = 1 for n=3
        "max_ms": 300.0,
    }
    assert latency_summary([]) == {
        "count": 0,
        "min_ms": None,
        "p50_ms": None,
        "p95_ms": None,
        "max_ms": None,
    }


def test_probe_stats_gives_the_query_endpoint_its_own_budget() -> None:
    # A real query takes seconds (generation); the cheap-endpoint 5 s budget
    # would classify every healthy query as blocked. Ticket 16: the query
    # probe is judged against the NFR-5 query budget instead.
    records = [
        {"endpoint": "query", "error": None, "status": 200, "ms": 12_000.0},
        {"endpoint": "query", "error": None, "status": 200, "ms": 20_000.1},  # over budget
        {"endpoint": "query", "error": "ReadTimeout", "status": None, "ms": 30_000.0},
        {"endpoint": "list", "error": None, "status": 200, "ms": 6000.0},  # over 5 s
    ]
    stats = probe_stats(records, 5000.0, query_max_latency_ms=20_000.0)
    assert stats["by_endpoint"]["query"] == {
        "count": 3,
        "blocked": 2,
        "min_ms": 12_000.0,
        "p50_ms": 20_000.1,
        "p95_ms": 20_000.1,  # nearest-rank: int(0.95 * (n - 1)) = 1 for n=3
        "max_ms": 30_000.0,
    }
    assert stats["by_endpoint"]["list"]["blocked"] == 1
    assert stats["blocked_total"] == 3


def test_probe_stats_query_budget_defaults_to_the_common_budget() -> None:
    records = [{"endpoint": "query", "error": None, "status": 200, "ms": 6000.0}]
    stats = probe_stats(records, 5000.0)
    assert stats["by_endpoint"]["query"]["blocked"] == 1
    assert stats["blocked_total"] == 1


def test_query_outcomes_counts_answered_abstained_failed() -> None:
    records = [
        {"endpoint": "query", "error": None, "status": 200, "abstained": False},
        {"endpoint": "query", "error": None, "status": 200, "abstained": False},
        {"endpoint": "query", "error": None, "status": 200, "abstained": True},
        {"endpoint": "query", "error": "ReadTimeout", "status": None, "abstained": None},
        {"endpoint": "query", "error": None, "status": 503, "abstained": None},
        # A 200 whose body carried no readable abstained flag is failed, not
        # answered — the documented classification the probe must implement.
        {"endpoint": "query", "error": None, "status": 200, "abstained": None},
        {"endpoint": "healthz", "error": None, "status": 200},
    ]
    assert query_outcomes(records) == {"answered": 2, "abstained": 1, "failed": 3}
    assert query_outcomes([]) == {"answered": 0, "abstained": 0, "failed": 0}


def test_blocked_records_keeps_the_tail_events_with_their_budgets() -> None:
    # The report must be self-contained evidence: the blocked records themselves
    # (not just counts) survive, each judged against its endpoint's budget.
    records = [
        {"endpoint": "healthz", "error": None, "status": 200, "ms": 10.0},
        {"endpoint": "list", "error": None, "status": 200, "ms": 6000.0},
        {"endpoint": "query", "error": None, "status": 200, "ms": 12_000.0},
        {"endpoint": "query", "error": "ReadTimeout", "status": None, "ms": 50_000.0},
        {"endpoint": "query", "error": None, "status": 503, "ms": 19_700.0},
    ]
    kept = blocked_records(records, 5000.0, query_max_latency_ms=20_000.0)
    assert kept == [records[1], records[3], records[4]]
    assert blocked_records(records, 5000.0) == [records[1], records[2], records[3], records[4]]
    assert blocked_records([], 5000.0) == []
    # An unrecognized endpoint is judged against the common budget, never
    # silently dropped from the evidence.
    unknown = [{"endpoint": "future", "error": None, "status": 200, "ms": 6000.0}]
    assert blocked_records(unknown, 5000.0) == unknown
