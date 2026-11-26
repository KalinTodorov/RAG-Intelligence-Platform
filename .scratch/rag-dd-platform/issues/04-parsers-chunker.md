# 04 — Parsers and chunker: documents become structured chunks (pure functions)

Spec of record: `specs/rag-dd-platform-v1.md` (FR-7, FR-11 partial, ingestion flow steps 4–5).

**What to build:** Pure, I/O-free parsing and chunking that later ingestion plugs in. Parsers for PDF (pdfplumber), HTML (BeautifulSoup), DOCX (python-docx), and plain text preserve page numbers and headings. The chunker works structure-first (sections), then by size (CHUNK_TOKENS=600, CHUNK_OVERLAP_TOKENS=80 defaults, 10–15% overlap), and every chunk carries ordinal, section title, page_start, page_end, and token_count. This ticket is deliberately parallel to 02/03: it needs only the toolchain skeleton and is verified entirely at the pure-function seam with committed fixture files.

**Blocked by:** 01 — Walking skeleton.

**Status:** ready-for-agent

- [ ] All four supported types parse with page numbers and headings preserved (fixture per type)
- [ ] Chunker respects section boundaries first, then token size with configured overlap
- [ ] Every chunk carries ordinal, section, page_start, page_end, token_count
- [ ] Unit tests cover boundaries, overlap, and page/section metadata at the pure-function seam (no DB, no network)
- [ ] Chunk size/overlap are configuration-driven, not hardcoded
- [ ] Coverage gate ratcheted per the plan