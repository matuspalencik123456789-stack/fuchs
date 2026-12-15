"""Worker entry point (process role: worker).

  python -m adpilot.main_worker                       # all queues
  python -m adpilot.main_worker --queues ai,default   # a dedicated pool

Periodic tasks: every Procrastinate worker runs the periodic deferrer and the
database de-duplicates deferrals (unique periodic id + timestamp), so no separate
scheduler process is required (M0 spike finding, docs/architecture/spikes/).

Observability: `platform.emit_queue_metrics` (every minute) writes CloudWatch EMF metrics
(namespace ADPILOT/Queue); Procrastinate's own worker heartbeat feeds ActiveWorkers and
WorkerHeartbeatAgeSeconds. OTel traces are enabled with ADP_OTEL_ENABLED.
"""

from __future__ import annotations

import argparse
import asyncio

from adpilot.ai.agents import check_output_schemas
from adpilot.ai.model_router.config import get_router
from adpilot.core.config import get_settings
from adpilot.core.db import get_database
from adpilot.core.jobs import QUEUES, job_app
from adpilot.core.logging import configure_logging
from adpilot.core.telemetry import configure_telemetry


async def _main(queues: list[str], concurrency: int, name: str) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    configure_telemetry(settings, engine=get_database().engine)  # traces for job DB work when enabled
    get_router()  # load + validate the model registry now: a bad registry fails the deploy, not a run
    check_output_schemas()  # every agent output model must convert to a strict schema (same reason)
    async with job_app.open_async():
        await job_app.run_worker_async(queues=queues, concurrency=concurrency, name=name, wait=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queues", default=",".join(QUEUES))
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--name", default="worker")
    args = parser.parse_args()
    queues = [q for q in args.queues.split(",") if q]
    unknown = set(queues) - set(QUEUES)
    if unknown:
        parser.error(f"unknown queues: {sorted(unknown)}")
    asyncio.run(_main(queues, args.concurrency, args.name))


if __name__ == "__main__":
    main()
