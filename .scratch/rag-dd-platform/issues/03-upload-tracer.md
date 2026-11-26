# 03 — Upload tracer: file in, 202 out, job reaches ready

Spec of record: `specs/rag-dd-platform-v1.md` (FR-6, FR-7, FR-8, AC-1 partial).

**What to build:** An authenticated member or admin uploads a file (multipart: file, optional title, visibility tenant|restricted, allowed_principals required when restricted) and immediately gets 202 with document_id, job_id, status pending — no parsing in the request. Unsupported types return 415, oversize returns 413 (MAX_UPLOAD_MB). The raw file lands in MinIO keyed by tenant and document id; a document row and job row are created. The ARQ worker picks the job and a stub pipeline moves it pending → processing → ready, observable via GET /v1/jobs/{job_id}. The jobs table has NO RLS, so the jobs endpoint must enforce an explicit tenant check AND a document-visibility check (an outsider must not learn about a restricted document's job). Dedup rule: per-tenant SHA-256 reuse returns the existing document ONLY if the caller is authorized for it; otherwise a generic 409 with no id, no title, and no ACL change (the uploader already possesses the content, so the existence oracle is moot). Upload never widens an existing ACL.

**Blocked by:** 02 — Identity and data foundation.

**Status:** done (2026-11-26)

- [x] Upload returns 202 with document/job ids without parsing inline; 415 for unsupported types; 413 above MAX_UPLOAD_MB
- [x] Raw file stored in object store keyed by tenant + document id; document and job rows created
- [x] Job lifecycle pending → processing → ready observable via GET /v1/jobs/{id} (stub pipeline)
- [x] Jobs endpoint enforces tenant check and document-visibility check: cross-tenant and unauthorized-restricted job access rejected
- [x] Authorized duplicate upload reuses the existing document; unauthorized duplicate gets generic 409 with no id/title/ACL change (test both)
- [x] restricted upload requires allowed_principals; member and admin may upload; ACL never widened by upload
- [x] Coverage gate ratcheted per the plan

Close notes: 87 tests pass, coverage 97.6% (gate 65). Both review axes run; fixes landed for
the stranded-pending-job recovery gap (re-upload re-enqueues; ARQ `_job_id` dedups) and the
concurrent-duplicate 500 (savepoint + reuse fallback). Authorized dedup reuse returns the
existing job's current status (pending/ready), not always pending — the spec contract is
{document_id, job_id, status}. Live compose smoke verified: rebuilt api+worker image, real
worker drove an uploaded job to ready, dedup/ACL/415 behaviors confirmed over HTTP.