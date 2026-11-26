"""Seam 2: ARQ task callable invoked directly (worker entrypoint is a stub at ticket 01)."""

from app.worker import WorkerSettings, ping


async def test_worker_stub_task_responds() -> None:
    assert await ping({}) == "pong"


def test_worker_settings_register_the_stub() -> None:
    assert ping in WorkerSettings.functions
