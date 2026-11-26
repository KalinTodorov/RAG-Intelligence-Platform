from typing import Any

from arq.connections import RedisSettings
from arq.typing import WorkerSettingsBase
from arq.worker import run_worker

from app.config import Settings
from app.logging import configure_logging


async def ping(ctx: dict[str, Any]) -> str:
    """Stub task proving the queue wiring; ingestion tasks land in ticket 03+."""
    return "pong"


class WorkerSettings(WorkerSettingsBase):
    functions = (ping,)
    redis_settings = RedisSettings.from_dsn(Settings().redis_url)


if __name__ == "__main__":
    configure_logging(Settings().log_level)
    run_worker(WorkerSettings)
