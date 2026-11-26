"""Seam 1: HTTP API boundary (httpx ASGI transport)."""

import httpx

from app.main import create_app


async def test_healthz_reports_liveness() -> None:
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
