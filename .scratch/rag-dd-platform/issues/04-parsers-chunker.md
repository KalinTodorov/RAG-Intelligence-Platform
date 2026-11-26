# 04 — Parsers and chunker: documents become structured chunks (pure functions)

Spec of record: `specs/rag-dd-platform-v1.md` (FR-7, FR-11 partial, ingestion flow steps 4–5).

**What to build:** Pure, I/O-free parsing and chunking that later ingestion plugs in. Parsers for PDF (pdfplumber), HTML (BeautifulSoup), DOCX (python-docx), and plain text preserve page numbers and headings. The chunker works structure-first (sections), then by size (CHUNK_TOKENS=600, CHUNK_OVERLAP_TOKENS=80 defaults, 10–15% overlap), and every chunk carries ordinal, section title, page_start, page_end, and token_count. This ticket is deliberately parallel to 02/03: it needs only the toolchain skeleton and is verified entirely at the pure-function seam with committed fixture files.

**Blocked by:** 01 — Walking skeleton.

**Status:** done (2026-11-26)

- [x] All four supported types parse with page numbers and headings preserved (fixture per type)
- [x] Chunker respects section boundaries first, then token size with configured overlap
- [x] Every chunk carries ordinal, section, page_start, page_end, token_count
- [x] Unit tests cover boundaries, overlap, and page/section metadata at the pure-function seam (no DB, no network)
- [x] Chunk size/overlap are configuration-driven, not hardcoded
- [x] Coverage gate ratcheted per the plan

Close notes: 132 tests pass, coverage 98.15% (gate 70). Both review axes run; fixes landed for
the HTML residual-text gap (bare div/font text — routine in EDGAR filings — is now captured in
document order, never dropped) and the TXT ALL-CAPS heuristic (letters-only rule so amount and
ticker lines cannot fabricate sections); window validation deduplicated into one shared rule.
Deliberate trade-offs documented in README: token counts are a local regex approximation (no
runtime tokenizer download, seam stays offline/pure); PDF headings are a font-size/bold-caps
heuristic (bold title-case at body size missed — refine against the real corpus in ticket 10);
HTML/DOCX report page 1 (no stored pagination); TXT pages split on form feeds. Fixtures (one
per type) committed under tests/fixtures/parsers/, regenerable via scripts/make_parser_fixtures.py
(fpdf2 is dev-only). Worker wiring (parse → chunk → embed → upsert) lands in ticket 05.