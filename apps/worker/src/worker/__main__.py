"""Start the arq worker: `python -m worker`; container healthcheck: `python -m worker --check`."""

import asyncio
import sys

from arq.worker import async_check_health, run_worker

from common.config import get_settings
from common.logging import configure_logging
from worker.main import WorkerSettings, build_redis_settings


def main(argv: list[str]) -> int:
    if "--check" in argv:
        return asyncio.run(async_check_health(build_redis_settings()))
    configure_logging(get_settings().log_level)
    run_worker(WorkerSettings, redis_settings=build_redis_settings())  # pyright: ignore[reportArgumentType]
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
