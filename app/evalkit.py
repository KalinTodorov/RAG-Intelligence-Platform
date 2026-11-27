"""Pure corpus-freeze and eval-dataset logic (ticket 11).

The freeze pins corpus identity (corpus_key) + SHA-256 content hashes for
every eval-corpus document: the EDGAR set plus committed fixtures (a
byte-identical subset of EDGAR, so hash dedup makes ingest idempotent) and
synthetic restricted memos. Database document ids are per-ingest UUIDs, so
the manifest joins to live documents through content_hash; the bulk-ingest
report's document ids are retained as provenance only.

Gold passages are verified with the SAME match rule as the citation
verifier — whitespace-collapsed, case-sensitive substring — against the
production parse + chunk output, so an admitted passage is always citable
from a single chunk. acl_negative passages must additionally be absent from
every corpus document outside the item's gold set.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.chunker import chunk_blocks
from app.edgar import ManifestEntry
from app.generation import collapse_whitespace
from app.parsers import parse_document
from app.personas import DEMO_RESTRICTED_PRINCIPALS, PERSONAS, TENANT_A_ID
from app.security import build_principals

ItemType = Literal["answerable", "unanswerable", "acl_negative"]


@dataclass(frozen=True)
class FileFacts:
    sha256: str
    size_bytes: int


class FreezeError(ValueError):
    """Every freeze problem at once — the corpus is not frozen until clean."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("corpus freeze failed:\n  " + "\n  ".join(problems))


class EdgarSource(BaseModel):
    accession: str
    url: str
    filename: str


class CorpusDocument(BaseModel):
    corpus_key: str
    sha256: str
    size_bytes: int
    title: str
    kind: Literal["edgar", "memo"]
    visibility: Literal["tenant", "restricted"]
    allowed_principals: list[str]
    fixture_path: str | None = None
    edgar: EdgarSource | None = None
    ticker: str | None = None
    form: str | None = None
    filed: str | None = None
    ingest_document_id: str | None = None


class CorpusManifest(BaseModel):
    manifest_version: int = 1
    frozen_at: str
    tenant_id: str
    documents: list[CorpusDocument]

    def by_key(self) -> dict[str, CorpusDocument]:
        return {doc.corpus_key: doc for doc in self.documents}


def build_manifest(
    *,
    edgar_entries: Mapping[str, ManifestEntry],
    ingest_records: Mapping[str, dict[str, Any]],
    fixtures: Mapping[str, FileFacts],
    memos: Mapping[str, FileFacts],
    frozen_at: str,
) -> CorpusManifest:
    """Pin the whole eval corpus. Fixtures must be byte-identical to an EDGAR
    entry (hash match); memos must be unique. Every EDGAR document must have
    a ready ingest record with a matching hash — the freeze certifies the
    corpus actually went through the normal upload path."""
    problems: list[str] = []
    documents: list[CorpusDocument] = []
    fixture_by_hash: dict[str, str] = {}

    for path, facts in sorted(fixtures.items()):
        if facts.sha256 in fixture_by_hash:
            problems.append(f"duplicate fixture hash: {path} and {fixture_by_hash[facts.sha256]}")
        fixture_by_hash[facts.sha256] = path

    for accession, entry in sorted(edgar_entries.items()):
        record = ingest_records.get(accession)
        if record is None:
            problems.append(f"{accession}: no ingest record in bulk-ingest report")
        elif record.get("status") != "ready":
            problems.append(f"{accession}: ingest not ready ({record.get('status')})")
        elif record.get("sha256") != entry.sha256:
            problems.append(f"{accession}: hash mismatch between manifest and ingest report")
        documents.append(
            CorpusDocument(
                corpus_key=accession,
                sha256=entry.sha256,
                size_bytes=entry.size_bytes,
                title=f"{entry.ticker} {entry.form} {entry.filed}",
                kind="edgar",
                visibility="tenant",
                allowed_principals=[],
                fixture_path=fixture_by_hash.get(entry.sha256),
                edgar=EdgarSource(
                    accession=entry.accession, url=entry.url, filename=entry.filename
                ),
                ticker=entry.ticker,
                form=entry.form,
                filed=entry.filed,
                ingest_document_id=(record or {}).get("document_id"),
            )
        )

    edgar_hashes = {entry.sha256 for entry in edgar_entries.values()}
    memo_hashes: set[str] = set()
    for path, facts in sorted(memos.items()):
        if facts.sha256 in edgar_hashes or facts.sha256 in memo_hashes:
            problems.append(f"memo hash collides with another corpus document: {path}")
        memo_hashes.add(facts.sha256)
        documents.append(
            CorpusDocument(
                corpus_key=Path(path).stem,
                sha256=facts.sha256,
                size_bytes=facts.size_bytes,
                title=Path(path).name,
                kind="memo",
                visibility="restricted",
                allowed_principals=list(DEMO_RESTRICTED_PRINCIPALS),
                fixture_path=path,
            )
        )

    matched = {doc.fixture_path for doc in documents if doc.fixture_path}
    for path in sorted(fixtures):
        if path not in matched:
            problems.append(f"fixture matches no EDGAR entry by content hash: {path}")

    if problems:
        raise FreezeError(problems)
    documents.sort(key=lambda d: d.corpus_key)
    return CorpusManifest(frozen_at=frozen_at, tenant_id=str(TENANT_A_ID), documents=documents)


class GoldPassage(BaseModel):
    document_id: str
    passage: str = Field(min_length=1)


class EvalItem(BaseModel):
    id: str = Field(min_length=1)
    type: ItemType
    question: str = Field(min_length=1)
    caller: str
    gold_document_ids: list[str] = []
    gold_passages: list[GoldPassage] = []
    reference_answer: str | None = None
    restricted_document_ids: list[str] = []
    absent_probes: list[str] = []
    notes: str | None = None


class EvalDataset(BaseModel):
    dataset_version: str
    items: list[EvalItem]


def caller_can_access(caller: str, doc: CorpusDocument, tenant_id: str) -> bool:
    """Mirror of the retrieval ACL predicate for a seeded persona: tenant
    match AND (tenant-wide OR principal overlap)."""
    persona = PERSONAS[caller]
    if str(persona.tenant_id) != tenant_id:
        return False
    if doc.visibility == "tenant":
        return True
    principals = set(build_principals(persona.sub, persona.groups))
    return bool(principals & set(doc.allowed_principals))


def validate_dataset(
    dataset: EvalDataset,
    manifest: CorpusManifest,
    *,
    min_items: int = 40,
    max_items: int = 60,
) -> list[str]:
    """Structural invariants of the ticket — every violation reported, empty
    list means the dataset is admissible (passage verification is separate)."""
    problems: list[str] = []
    if not min_items <= len(dataset.items) <= max_items:
        problems.append(f"item count {len(dataset.items)} outside {min_items}-{max_items}")
    docs = manifest.by_key()
    seen: set[str] = set()

    for item in dataset.items:
        if item.id in seen:
            problems.append(f"duplicate item id: {item.id}")
        seen.add(item.id)
        if item.caller not in PERSONAS:
            problems.append(f"{item.id}: unknown persona {item.caller!r}")
            continue
        for key in [*item.gold_document_ids, *item.restricted_document_ids]:
            if key not in docs:
                problems.append(f"{item.id}: unknown corpus key {key!r}")
        for gp in item.gold_passages:
            if gp.document_id not in item.gold_document_ids:
                problems.append(
                    f"{item.id}: passage document {gp.document_id!r} not in gold_document_ids"
                )

        if item.type == "answerable":
            if not item.reference_answer:
                problems.append(f"{item.id}: answerable item needs reference_answer")
            if not item.gold_document_ids or not item.gold_passages:
                problems.append(f"{item.id}: answerable item needs gold documents and passages")
            if item.restricted_document_ids:
                problems.append(f"{item.id}: answerable item must not set restricted_document_ids")
            for key in item.gold_document_ids:
                if key in docs and not caller_can_access(
                    item.caller, docs[key], manifest.tenant_id
                ):
                    problems.append(
                        f"{item.id}: caller {item.caller!r} cannot access gold document {key!r}"
                    )
        elif item.type == "unanswerable":
            if item.gold_document_ids or item.gold_passages or item.reference_answer:
                problems.append(
                    f"{item.id}: unanswerable item must have no gold or reference_answer"
                )
            if item.restricted_document_ids:
                problems.append(
                    f"{item.id}: unanswerable item must not set restricted_document_ids"
                )
            cross_tenant = str(PERSONAS[item.caller].tenant_id) != manifest.tenant_id
            if not item.absent_probes and not cross_tenant:
                problems.append(
                    f"{item.id}: unanswerable item needs absent_probes or a cross-tenant caller"
                )
        else:  # acl_negative
            if not item.restricted_document_ids:
                problems.append(f"{item.id}: acl_negative item needs restricted_document_ids")
            if set(item.gold_document_ids) != set(item.restricted_document_ids):
                problems.append(
                    f"{item.id}: acl_negative gold_document_ids must equal restricted_document_ids"
                )
            if not item.gold_passages:
                problems.append(f"{item.id}: acl_negative item needs gold passages")
            if item.reference_answer:
                problems.append(f"{item.id}: reference_answer is for answerable items only")
            for key in item.restricted_document_ids:
                if key not in docs:
                    continue
                if docs[key].visibility != "restricted":
                    problems.append(
                        f"{item.id}: document {key!r} is not restricted in the manifest"
                    )
                if caller_can_access(item.caller, docs[key], manifest.tenant_id):
                    problems.append(
                        f"{item.id}: caller {item.caller!r} CAN access restricted document {key!r}"
                    )
        if item.absent_probes and item.type != "unanswerable":
            problems.append(f"{item.id}: absent_probes are for unanswerable items only")

    return problems


@dataclass(frozen=True)
class ExistenceQuery:
    qid: str
    corpus_key: str
    passage: str


@dataclass(frozen=True)
class AbsenceQuery:
    qid: str
    text: str
    case_sensitive: bool
    exclude: frozenset[str]


def build_queries(dataset: EvalDataset) -> tuple[list[ExistenceQuery], list[AbsenceQuery]]:
    existence: list[ExistenceQuery] = []
    absence: list[AbsenceQuery] = []
    for item in dataset.items:
        for i, gp in enumerate(item.gold_passages):
            existence.append(ExistenceQuery(f"{item.id}:p{i}", gp.document_id, gp.passage))
            if item.type == "acl_negative":
                absence.append(
                    AbsenceQuery(
                        f"{item.id}:x{i}",
                        gp.passage,
                        case_sensitive=True,
                        exclude=frozenset(item.gold_document_ids),
                    )
                )
        for i, probe in enumerate(item.absent_probes):
            absence.append(
                AbsenceQuery(f"{item.id}:a{i}", probe, case_sensitive=False, exclude=frozenset())
            )
    return existence, absence


@dataclass(frozen=True)
class ScanResult:
    existence: dict[str, bool]
    absence: dict[str, bool]


def scan_document(
    data: bytes,
    filename: str,
    existence: Sequence[ExistenceQuery],
    absence: Sequence[AbsenceQuery],
) -> ScanResult:
    """One corpus document against its queries — pure, so the verify script
    can run it in a process pool. Existence uses chunk text (the citable
    unit); absence uses the whole parsed text (stricter)."""
    blocks = parse_document(data, filename)
    chunk_texts = [collapse_whitespace(c.text) for c in chunk_blocks(blocks)]
    full_text = collapse_whitespace(" ".join(b.text for b in blocks))
    full_folded = full_text.casefold()

    found: dict[str, bool] = {}
    for query in existence:
        needle = collapse_whitespace(query.passage)
        found[query.qid] = bool(needle) and any(needle in text for text in chunk_texts)
    present: dict[str, bool] = {}
    for absent in absence:
        needle = collapse_whitespace(absent.text)
        haystack = full_text if absent.case_sensitive else full_folded
        if not absent.case_sensitive:
            needle = needle.casefold()
        present[absent.qid] = bool(needle) and needle in haystack
    return ScanResult(existence=found, absence=present)


def existence_violations(
    queries: Sequence[ExistenceQuery], scans: Mapping[str, ScanResult]
) -> list[str]:
    problems: list[str] = []
    for query in queries:
        scan = scans.get(query.corpus_key)
        if scan is None or not scan.existence.get(query.qid, False):
            problems.append(
                f"{query.qid}: gold passage not verbatim in any chunk of {query.corpus_key}"
            )
    return problems


def absence_violations(
    queries: Sequence[AbsenceQuery], scans: Mapping[str, ScanResult]
) -> list[str]:
    problems: list[str] = []
    for query in queries:
        hits = sorted(
            key
            for key, scan in scans.items()
            if key not in query.exclude and scan.absence.get(query.qid, False)
        )
        if hits:
            problems.append(f"{query.qid}: text found outside its gold set in: {', '.join(hits)}")
    return problems


def per_item_report(dataset: EvalDataset, violations: Sequence[str]) -> list[dict[str, Any]]:
    """Attribute passage/exclusivity violations (keyed by item-id-prefixed
    qids) back to their items for the verification report."""
    report: list[dict[str, Any]] = []
    for item in dataset.items:
        item_violations = [
            v
            for v in violations
            if v.startswith(("passage:", "exclusivity:")) and f"{item.id}:" in v
        ]
        report.append(
            {
                "id": item.id,
                "type": item.type,
                "caller": item.caller,
                "gold_passages": len(item.gold_passages),
                "status": "fail" if item_violations else "pass",
                "violations": item_violations,
            }
        )
    return report
