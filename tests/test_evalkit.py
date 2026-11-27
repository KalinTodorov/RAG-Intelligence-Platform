"""Ticket 11: pure corpus-freeze and eval-dataset logic (seam 3, no I/O).

The freeze pins corpus identity + content hashes; the dataset validator
enforces the ticket's item invariants; the scan verifies gold passages with
the SAME match rule as the citation verifier (whitespace-collapsed,
case-sensitive) against production parse + chunk output.
"""

import hashlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.edgar import ManifestEntry
from app.evalkit import (
    AbsenceQuery,
    CorpusDocument,
    CorpusManifest,
    EvalDataset,
    EvalItem,
    ExistenceQuery,
    FileFacts,
    FreezeError,
    GoldPassage,
    ScanResult,
    absence_violations,
    build_manifest,
    build_queries,
    caller_can_access,
    existence_violations,
    per_item_report,
    scan_document,
    validate_dataset,
)
from app.personas import DEMO_RESTRICTED_PRINCIPALS, PERSONAS, TENANT_A_ID, TENANT_B_ID
from app.security import build_principals

ACCESSION = "0000320193-24-000123"
FIXTURE_PATH = "tests/fixtures/filings/aapl-20240928.htm"
MEMO_PATH = "tests/fixtures/memos/memo-project-falcon.txt"
EMPTY_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def facts(data: bytes) -> FileFacts:
    return FileFacts(sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))


def entry(sha256: str = EMPTY_SHA) -> ManifestEntry:
    return ManifestEntry(
        ticker="AAPL",
        cik=320193,
        accession=ACCESSION,
        form="10-K",
        filed="2024-11-01",
        url="https://www.sec.gov/Archives/edgar/data/320193/aapl.htm",
        filename="filings/aapl.htm",
        sha256=sha256,
        size_bytes=0,
    )


def ready_record(sha256: str = EMPTY_SHA) -> dict[str, Any]:
    return {"accession": ACCESSION, "status": "ready", "sha256": sha256, "document_id": "doc-1"}


def build(
    *,
    edgar: dict[str, ManifestEntry] | None = None,
    records: dict[str, dict[str, Any]] | None = None,
    fixtures: dict[str, FileFacts] | None = None,
    memos: dict[str, FileFacts] | None = None,
) -> CorpusManifest:
    return build_manifest(
        edgar_entries=edgar if edgar is not None else {ACCESSION: entry()},
        ingest_records=records if records is not None else {ACCESSION: ready_record()},
        fixtures=fixtures if fixtures is not None else {},
        memos=memos if memos is not None else {},
        frozen_at="2026-11-27T00:00:00+00:00",
    )


class TestBuildManifest:
    def test_edgar_document_pinned_with_ingest_provenance(self) -> None:
        manifest = build()
        assert manifest.tenant_id == str(TENANT_A_ID)
        assert len(manifest.documents) == 1
        doc = manifest.documents[0]
        assert doc.corpus_key == ACCESSION
        assert doc.kind == "edgar"
        assert doc.sha256 == entry().sha256
        assert doc.title == "AAPL 10-K 2024-11-01"
        assert doc.visibility == "tenant"
        assert doc.allowed_principals == []
        assert doc.fixture_path is None
        assert doc.ingest_document_id == "doc-1"
        assert doc.edgar is not None and doc.edgar.accession == ACCESSION

    def test_fixture_matching_edgar_hash_is_recorded_not_duplicated(self) -> None:
        manifest = build(fixtures={FIXTURE_PATH: facts(b"")})
        assert len(manifest.documents) == 1
        assert manifest.documents[0].fixture_path == FIXTURE_PATH

    def test_memo_is_restricted_to_demo_principals(self) -> None:
        manifest = build(memos={MEMO_PATH: facts(b"memo text")})
        assert len(manifest.documents) == 2
        memo = next(d for d in manifest.documents if d.kind == "memo")
        assert memo.corpus_key == "memo-project-falcon"
        assert memo.visibility == "restricted"
        assert memo.allowed_principals == DEMO_RESTRICTED_PRINCIPALS
        assert memo.fixture_path == MEMO_PATH
        assert memo.ingest_document_id is None
        assert memo.edgar is None

    def test_documents_sorted_by_corpus_key(self) -> None:
        manifest = build(memos={MEMO_PATH: facts(b"memo text")})
        keys = [d.corpus_key for d in manifest.documents]
        assert keys == sorted(keys)

    def test_missing_ingest_record_fails_loud(self) -> None:
        with pytest.raises(FreezeError, match="no ingest record"):
            build(records={})

    def test_not_ready_ingest_fails_loud(self) -> None:
        record = ready_record() | {"status": "failed"}
        with pytest.raises(FreezeError, match="not ready"):
            build(records={ACCESSION: record})

    def test_ingest_hash_mismatch_fails_loud(self) -> None:
        with pytest.raises(FreezeError, match="hash mismatch"):
            build(records={ACCESSION: ready_record(sha256="0" * 64)})

    def test_unknown_fixture_fails_loud(self) -> None:
        with pytest.raises(FreezeError, match="matches no EDGAR entry"):
            build(fixtures={FIXTURE_PATH: facts(b"not in edgar")})

    def test_duplicate_fixture_hash_fails_loud(self) -> None:
        with pytest.raises(FreezeError, match="duplicate fixture"):
            build(
                fixtures={
                    FIXTURE_PATH: facts(b""),
                    "tests/fixtures/filings/copy.htm": facts(b""),
                }
            )

    def test_memo_colliding_with_edgar_hash_fails_loud(self) -> None:
        with pytest.raises(FreezeError, match="collides"):
            build(memos={MEMO_PATH: facts(b"")})

    def test_all_problems_reported_together(self) -> None:
        with pytest.raises(FreezeError) as exc:
            build(records={}, fixtures={FIXTURE_PATH: facts(b"unknown")})
        assert len(exc.value.problems) == 2


def manifest_with_memo() -> CorpusManifest:
    return build(
        fixtures={FIXTURE_PATH: facts(b"")},
        memos={MEMO_PATH: facts(b"memo text")},
    )


def item(**overrides: Any) -> EvalItem:
    base: dict[str, Any] = {
        "id": "ans-01",
        "type": "answerable",
        "question": "What was AAPL's revenue?",
        "caller": "member-a",
        "gold_document_ids": [ACCESSION],
        "gold_passages": [GoldPassage(document_id=ACCESSION, passage="Net sales were 391 billion")],
        "reference_answer": "391 billion USD.",
    }
    return EvalItem(**(base | overrides))


def dataset(*items: EvalItem) -> EvalDataset:
    return EvalDataset(dataset_version="1", items=list(items))


def validate(ds: EvalDataset, manifest: CorpusManifest | None = None) -> list[str]:
    return validate_dataset(ds, manifest or manifest_with_memo(), min_items=1, max_items=60)


class TestValidateDataset:
    def test_valid_answerable_item(self) -> None:
        assert validate(dataset(item())) == []

    def test_item_count_below_range(self) -> None:
        problems = validate_dataset(dataset(item()), manifest_with_memo())
        assert any("40" in p for p in problems)

    def test_duplicate_item_ids(self) -> None:
        problems = validate(dataset(item(), item()))
        assert any("duplicate item id" in p for p in problems)

    def test_unknown_persona(self) -> None:
        problems = validate(dataset(item(caller="nobody")))
        assert any("unknown persona" in p for p in problems)

    def test_unknown_corpus_key(self) -> None:
        problems = validate(dataset(item(gold_document_ids=["nope"])))
        assert any("unknown corpus key" in p for p in problems)

    def test_answerable_requires_reference_answer(self) -> None:
        problems = validate(dataset(item(reference_answer=None)))
        assert any("reference_answer" in p for p in problems)

    def test_answerable_requires_gold(self) -> None:
        problems = validate(dataset(item(gold_document_ids=[], gold_passages=[])))
        assert any("gold" in p for p in problems)

    def test_passage_document_must_be_gold(self) -> None:
        problems = validate(
            dataset(
                item(gold_passages=[GoldPassage(document_id="memo-project-falcon", passage="x")])
            )
        )
        assert any("not in gold_document_ids" in p for p in problems)

    def test_answerable_caller_must_access_gold_documents(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="ans-memo",
                    caller="member-a",
                    gold_document_ids=["memo-project-falcon"],
                    gold_passages=[
                        GoldPassage(document_id="memo-project-falcon", passage="1.85 billion")
                    ],
                )
            )
        )
        assert any("cannot access" in p for p in problems)

    def test_insider_can_answer_from_restricted_memo(self) -> None:
        assert (
            validate(
                dataset(
                    item(
                        id="ans-memo",
                        caller="insider",
                        gold_document_ids=["memo-project-falcon"],
                        gold_passages=[
                            GoldPassage(document_id="memo-project-falcon", passage="1.85 billion")
                        ],
                    )
                )
            )
            == []
        )

    def test_unanswerable_must_have_no_gold(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="una-01",
                    type="unanswerable",
                    reference_answer=None,
                    gold_document_ids=[ACCESSION],
                )
            )
        )
        assert any("unanswerable" in p for p in problems)

    def test_valid_unanswerable_with_absent_probes(self) -> None:
        assert (
            validate(
                dataset(
                    item(
                        id="una-01",
                        type="unanswerable",
                        reference_answer=None,
                        gold_document_ids=[],
                        gold_passages=[],
                        absent_probes=["Northwind Analytics"],
                    )
                )
            )
            == []
        )

    def test_absent_probes_only_on_unanswerable(self) -> None:
        problems = validate(dataset(item(absent_probes=["x"])))
        assert any("absent_probes" in p for p in problems)

    def test_acl_negative_requires_restricted_documents(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="acl-01",
                    type="acl_negative",
                    caller="outsider",
                    reference_answer=None,
                    restricted_document_ids=[],
                )
            )
        )
        assert any("restricted_document_ids" in p for p in problems)

    def test_acl_negative_gold_must_equal_restricted_set(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="acl-01",
                    type="acl_negative",
                    caller="outsider",
                    reference_answer=None,
                    gold_document_ids=[ACCESSION],
                    gold_passages=[GoldPassage(document_id=ACCESSION, passage="x")],
                    restricted_document_ids=["memo-project-falcon"],
                )
            )
        )
        assert any("gold_document_ids" in p for p in problems)

    def test_acl_negative_restricted_doc_must_be_restricted(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="acl-01",
                    type="acl_negative",
                    caller="outsider",
                    reference_answer=None,
                    gold_document_ids=[ACCESSION],
                    gold_passages=[GoldPassage(document_id=ACCESSION, passage="x")],
                    restricted_document_ids=[ACCESSION],
                )
            )
        )
        assert any("not restricted" in p for p in problems)

    def test_acl_negative_caller_must_not_access_restricted_docs(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="acl-01",
                    type="acl_negative",
                    caller="insider",
                    reference_answer=None,
                    gold_document_ids=["memo-project-falcon"],
                    gold_passages=[
                        GoldPassage(document_id="memo-project-falcon", passage="1.85 billion")
                    ],
                    restricted_document_ids=["memo-project-falcon"],
                )
            )
        )
        assert any("CAN access" in p for p in problems)

    def test_valid_acl_negative(self) -> None:
        assert (
            validate(
                dataset(
                    item(
                        id="acl-01",
                        type="acl_negative",
                        caller="outsider",
                        reference_answer=None,
                        gold_document_ids=["memo-project-falcon"],
                        gold_passages=[
                            GoldPassage(document_id="memo-project-falcon", passage="1.85 billion")
                        ],
                        restricted_document_ids=["memo-project-falcon"],
                    )
                )
            )
            == []
        )

    def test_user_b_cannot_access_tenant_a_corpus(self) -> None:
        problems = validate(dataset(item(caller="user-b")))
        assert any("cannot access" in p for p in problems)

    def test_answerable_must_not_set_restricted_ids(self) -> None:
        problems = validate(dataset(item(restricted_document_ids=["memo-project-falcon"])))
        assert any("must not set restricted_document_ids" in p for p in problems)

    def test_unanswerable_must_not_set_restricted_ids(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="una-01",
                    type="unanswerable",
                    reference_answer=None,
                    gold_document_ids=[],
                    gold_passages=[],
                    absent_probes=["x"],
                    restricted_document_ids=["memo-project-falcon"],
                )
            )
        )
        assert any("must not set restricted_document_ids" in p for p in problems)

    def test_acl_negative_needs_gold_passages(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="acl-01",
                    type="acl_negative",
                    caller="outsider",
                    reference_answer=None,
                    gold_document_ids=["memo-project-falcon"],
                    gold_passages=[],
                    restricted_document_ids=["memo-project-falcon"],
                )
            )
        )
        assert any("needs gold passages" in p for p in problems)

    def test_acl_negative_must_not_carry_reference_answer(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="acl-01",
                    type="acl_negative",
                    caller="outsider",
                    gold_document_ids=["memo-project-falcon"],
                    gold_passages=[
                        GoldPassage(document_id="memo-project-falcon", passage="1.85 billion")
                    ],
                    restricted_document_ids=["memo-project-falcon"],
                )
            )
        )
        assert any("reference_answer is for answerable" in p for p in problems)

    def test_acl_negative_unknown_restricted_key(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="acl-01",
                    type="acl_negative",
                    caller="outsider",
                    reference_answer=None,
                    gold_document_ids=["nope"],
                    gold_passages=[GoldPassage(document_id="nope", passage="x")],
                    restricted_document_ids=["nope"],
                )
            )
        )
        assert any("unknown corpus key" in p for p in problems)

    def test_unanswerable_same_tenant_needs_evidence(self) -> None:
        problems = validate(
            dataset(
                item(
                    id="una-01",
                    type="unanswerable",
                    reference_answer=None,
                    gold_document_ids=[],
                    gold_passages=[],
                )
            )
        )
        assert any("absent_probes or a cross-tenant caller" in p for p in problems)

    def test_unanswerable_cross_tenant_needs_no_probes(self) -> None:
        assert (
            validate(
                dataset(
                    item(
                        id="una-x",
                        type="unanswerable",
                        caller="user-b",
                        reference_answer=None,
                        gold_document_ids=[],
                        gold_passages=[],
                    )
                )
            )
            == []
        )


class TestCallerAccess:
    def test_tenant_document_open_to_same_tenant(self) -> None:
        doc = manifest_with_memo().documents[0]
        assert caller_can_access("member-a", doc, str(TENANT_A_ID))

    def test_cross_tenant_denied(self) -> None:
        doc = manifest_with_memo().documents[0]
        assert not caller_can_access("user-b", doc, str(TENANT_A_ID))

    def test_restricted_denied_without_group(self) -> None:
        memo = next(d for d in manifest_with_memo().documents if d.kind == "memo")
        assert not caller_can_access("outsider", memo, str(TENANT_A_ID))
        assert not caller_can_access("admin-a", memo, str(TENANT_A_ID))

    def test_restricted_allowed_with_group(self) -> None:
        memo = next(d for d in manifest_with_memo().documents if d.kind == "memo")
        assert caller_can_access("insider", memo, str(TENANT_A_ID))

    @given(
        persona_key=st.sampled_from(sorted(PERSONAS)),
        visibility=st.sampled_from(["tenant", "restricted"]),
        groups=st.lists(
            st.sampled_from(["deal-confidential", "research", "deal-team", "other"]), max_size=3
        ),
        same_tenant=st.booleans(),
    )
    def test_mirror_matches_acl_predicate_shape(
        self, persona_key: str, visibility: str, groups: list[str], same_tenant: bool
    ) -> None:
        # app/acl.py: tenant match AND (visibility = 'tenant' OR principal
        # overlap). The pure mirror must agree for arbitrary principals.
        persona = PERSONAS[persona_key]
        other_tenant = TENANT_B_ID if persona.tenant_id == TENANT_A_ID else TENANT_A_ID
        tenant = str(persona.tenant_id if same_tenant else other_tenant)
        doc = CorpusDocument(
            corpus_key="d",
            sha256="0" * 64,
            size_bytes=0,
            title="t",
            kind="memo",
            visibility=visibility,  # type: ignore[arg-type]
            allowed_principals=[f"group:{g}" for g in groups],
        )
        principals = set(build_principals(persona.sub, persona.groups))
        expected = same_tenant and (
            visibility == "tenant" or bool(principals & set(doc.allowed_principals))
        )
        assert caller_can_access(persona_key, doc, tenant) == expected


MEMO_BYTES = (
    b"# Project Falcon\n\n"
    b"The proposed consideration is 1.85 billion USD in cash, equivalent to\n"
    b"42.50 USD per share on a fully diluted basis.\n\n"
    b"## Key Terms\n\n"
    b"The termination fee is 65 million USD payable by Northwind Analytics.\n"
)


def existence(qid: str, passage: str, key: str = "doc-a") -> ExistenceQuery:
    return ExistenceQuery(qid=qid, corpus_key=key, passage=passage)


def absence(qid: str, text: str, *, case_sensitive: bool = True) -> AbsenceQuery:
    return AbsenceQuery(qid=qid, text=text, case_sensitive=case_sensitive, exclude=frozenset())


class TestScanDocument:
    def test_passage_found_with_collapsed_whitespace(self) -> None:
        result = scan_document(
            MEMO_BYTES,
            "memo.txt",
            existence=[
                existence("p1", "1.85 billion USD in cash, equivalent to 42.50 USD per share")
            ],
            absence=[],
        )
        assert result.existence["p1"] is True

    def test_passage_case_sensitive(self) -> None:
        result = scan_document(
            MEMO_BYTES,
            "memo.txt",
            existence=[existence("p1", "1.85 BILLION USD in cash")],
            absence=[],
        )
        assert result.existence["p1"] is False

    def test_passage_absent(self) -> None:
        result = scan_document(
            MEMO_BYTES, "memo.txt", existence=[existence("p1", "9.99 billion USD")], absence=[]
        )
        assert result.existence["p1"] is False

    def test_passage_crossing_heading_is_not_citable(self) -> None:
        # Chunks never cross sections, so a span across the heading can never
        # be quoted verbatim from a single chunk — existence must fail.
        result = scan_document(
            MEMO_BYTES,
            "memo.txt",
            existence=[existence("p1", "fully diluted basis. Key Terms The termination fee")],
            absence=[],
        )
        assert result.existence["p1"] is False

    def test_absence_detects_presence_case_insensitive(self) -> None:
        result = scan_document(
            MEMO_BYTES,
            "memo.txt",
            existence=[],
            absence=[
                absence("a1", "northwind analytics", case_sensitive=False),
                absence("a2", "NORTHWIND"),
            ],
        )
        assert result.absence["a1"] is True
        assert result.absence["a2"] is False

    def test_absent_text_not_found(self) -> None:
        result = scan_document(
            MEMO_BYTES,
            "memo.txt",
            existence=[],
            absence=[absence("a1", "Meridian Logistics", case_sensitive=False)],
        )
        assert result.absence["a1"] is False


class TestAggregation:
    def test_existence_violation_when_passage_missing(self) -> None:
        queries = [existence("i1:p0", "hello")]
        scans = {"doc-a": ScanResult(existence={"i1:p0": False}, absence={})}
        assert any("i1:p0" in v for v in existence_violations(queries, scans))

    def test_existence_violation_when_document_unscanned(self) -> None:
        assert existence_violations([existence("i1:p0", "hello")], {}) != []

    def test_existence_ok(self) -> None:
        queries = [existence("i1:p0", "hello")]
        scans = {"doc-a": ScanResult(existence={"i1:p0": True}, absence={})}
        assert existence_violations(queries, scans) == []

    def test_absence_violation_outside_excluded_docs(self) -> None:
        queries = [
            AbsenceQuery(
                qid="i1:x0", text="secret", case_sensitive=True, exclude=frozenset({"doc-a"})
            )
        ]
        scans = {
            "doc-a": ScanResult(existence={}, absence={"i1:x0": True}),
            "doc-b": ScanResult(existence={}, absence={"i1:x0": True}),
        }
        violations = absence_violations(queries, scans)
        assert len(violations) == 1
        assert "doc-b" in violations[0] and "doc-a" not in violations[0]

    def test_absence_ok_when_only_in_excluded_doc(self) -> None:
        queries = [
            AbsenceQuery(
                qid="i1:x0", text="secret", case_sensitive=True, exclude=frozenset({"doc-a"})
            )
        ]
        scans = {
            "doc-a": ScanResult(existence={}, absence={"i1:x0": True}),
            "doc-b": ScanResult(existence={}, absence={"i1:x0": False}),
        }
        assert absence_violations(queries, scans) == []


class TestPerItemReport:
    def test_attributes_violations_to_items(self) -> None:
        ds = dataset(item(), item(id="ans-02"))
        violations = [
            "structure: ans-01: something",
            "passage: ans-01:p0: gold passage not verbatim in any chunk of doc",
            "exclusivity: ans-02:x0: text found outside its gold set in: doc-b",
        ]
        report = per_item_report(ds, violations)
        by_id = {r["id"]: r for r in report}
        assert by_id["ans-01"]["status"] == "fail"
        assert len(by_id["ans-01"]["violations"]) == 1  # structure violations not attributed
        assert by_id["ans-02"]["status"] == "fail"
        assert all(r["status"] == "pass" for r in per_item_report(ds, []))


class TestBuildQueries:
    def test_queries_from_dataset(self) -> None:
        ds = dataset(
            item(),
            item(
                id="acl-01",
                type="acl_negative",
                caller="outsider",
                reference_answer=None,
                gold_document_ids=["memo-project-falcon"],
                gold_passages=[
                    GoldPassage(document_id="memo-project-falcon", passage="1.85 billion")
                ],
                restricted_document_ids=["memo-project-falcon"],
            ),
            item(
                id="una-01",
                type="unanswerable",
                reference_answer=None,
                gold_document_ids=[],
                gold_passages=[],
                absent_probes=["Northwind Analytics"],
            ),
        )
        existence, absence = build_queries(ds)
        assert {q.corpus_key for q in existence} == {ACCESSION, "memo-project-falcon"}
        acl_absence = next(q for q in absence if q.qid.startswith("acl-01"))
        assert acl_absence.exclude == frozenset({"memo-project-falcon"})
        assert acl_absence.case_sensitive is True
        probe = next(q for q in absence if q.qid.startswith("una-01"))
        assert probe.case_sensitive is False
        assert probe.exclude == frozenset()
