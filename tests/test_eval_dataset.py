"""Ticket 11: the committed eval dataset is admissible (CI-safe subset).

Full-corpus passage verification (320 EDGAR documents) is a local scripted
step — scripts/verify_eval_dataset.py — whose report is committed as
evidence. CI verifies structure, fixture integrity, and every gold passage
whose gold documents are committed fixtures, so no download is ever needed.
"""

import hashlib
from pathlib import Path

import pytest

from app.evalkit import (
    CorpusManifest,
    EvalDataset,
    ExistenceQuery,
    ScanResult,
    scan_document,
    validate_dataset,
)
from app.personas import PERSONAS

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def manifest() -> CorpusManifest:
    return CorpusManifest.model_validate_json(
        (ROOT / "eval" / "corpus-manifest.json").read_text(encoding="utf-8")
    )


@pytest.fixture(scope="module")
def dataset() -> EvalDataset:
    return EvalDataset.model_validate_json(
        (ROOT / "eval" / "dataset-v1.json").read_text(encoding="utf-8")
    )


def test_structure_is_admissible(manifest: CorpusManifest, dataset: EvalDataset) -> None:
    assert validate_dataset(dataset, manifest) == []


def test_covers_all_types_and_all_five_personas(dataset: EvalDataset) -> None:
    assert {i.type for i in dataset.items} == {"answerable", "unanswerable", "acl_negative"}
    assert {i.caller for i in dataset.items} == set(PERSONAS)


def test_committed_fixture_hashes_match_the_freeze(manifest: CorpusManifest) -> None:
    for doc in manifest.documents:
        if doc.fixture_path is None:
            continue
        data = (ROOT / doc.fixture_path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == doc.sha256, doc.corpus_key
        assert len(data) == doc.size_bytes, doc.corpus_key


def test_fixture_backed_gold_passages_are_verbatim(
    manifest: CorpusManifest, dataset: EvalDataset
) -> None:
    docs = manifest.by_key()
    fixture_keys = {d.corpus_key for d in manifest.documents if d.fixture_path}
    queries_by_doc: dict[str, list[ExistenceQuery]] = {}
    checks: list[tuple[str, str, str]] = []  # (item_id, corpus_key, qid)
    for item in dataset.items:
        if not item.gold_passages or not set(item.gold_document_ids) <= fixture_keys:
            continue  # EDGAR-only gold: verified by the local full-corpus script
        for i, gp in enumerate(item.gold_passages):
            qid = f"{item.id}:p{i}"
            queries_by_doc.setdefault(gp.document_id, []).append(
                ExistenceQuery(qid=qid, corpus_key=gp.document_id, passage=gp.passage)
            )
            checks.append((item.id, gp.document_id, qid))

    results: dict[str, ScanResult] = {}
    for key, queries in queries_by_doc.items():
        path = ROOT / docs[key].fixture_path
        results[key] = scan_document(path.read_bytes(), path.name, queries, [])
    for item_id, key, qid in checks:
        assert results[key].existence[qid], f"{item_id}: passage not verbatim ({qid})"
    assert len({item_id for item_id, _, _ in checks}) >= 25
