"""Seam 1: request_id propagation and JSON structured logging."""

import json

import httpx
from pytest import CaptureFixture

from app.main import create_app


async def test_request_logs_are_json_with_request_id(capsys: CaptureFixture[str]) -> None:
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")

    request_id = response.headers["x-request-id"]
    assert request_id

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert lines, "expected at least one log line for the request"
    entries = [json.loads(line) for line in lines]
    assert all(entry.get("request_id") == request_id for entry in entries)
    assert any(
        entry.get("event") == "http_request" and entry.get("status_code") == 200
        for entry in entries
    )
