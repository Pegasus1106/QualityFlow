"""Jobs worker process: leased job execution lanes plus the periodic incident detector.

Lanes keep a long replay from blocking investigations while preserving training concurrency 1:
  lane "ml":     train, final_evaluate, dataset_validate
  lane "stream": replay, backfill
  lane "assist": investigate, dataset_validate
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time

from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from qf_core import jobs
from qf_core.db import worker_engine
from qf_core.settings import get_settings
from qf_core.telemetry import configure, log

from . import detector, handlers
from .relay import update_gauges

logger = logging.getLogger("qf.jobs_worker")
LANES = {
    "ml": ["train", "final_evaluate", "dataset_validate"],
    "stream": ["replay", "backfill"],
    "assist": ["investigate", "dataset_validate"],
}


def run_once(engine: Engine, owner: str, kinds: list[str] | None = None) -> bool:
    lease = jobs.acquire(engine, owner, get_settings().job_lease_s, kinds)
    if lease is None:
        return False
    log(
        logger,
        logging.INFO,
        "job leased",
        job_id=str(lease.job_id),
        kind=lease.kind,
        generation=lease.generation,
        attempt=lease.attempts,
    )
    handlers.run(engine, lease)
    return True


def lane(engine: Engine, name: str, kinds: list[str], stop: threading.Event) -> None:
    owner = f"jobs-{name}-{socket.gethostname()}-{os.getpid()}"
    while not stop.is_set():
        try:
            if not run_once(engine, owner, kinds):
                stop.wait(0.5)
        except OperationalError as exc:
            log(logger, logging.WARNING, "database unavailable; lane pausing", lane=name, error=str(exc)[:200])
            stop.wait(2)


def main() -> None:
    from prometheus_client import start_http_server

    configure("qf-jobs")
    s = get_settings()
    start_http_server(int(os.environ.get("QF_METRICS_PORT", "9103")))
    engine = worker_engine()
    stop = threading.Event()
    threads = [
        threading.Thread(target=lane, args=(engine, n, k, stop), daemon=True, name=f"lane-{n}")
        for n, k in LANES.items()
    ]
    for t in threads:
        t.start()
    log(logger, logging.INFO, "jobs worker started", lanes=list(LANES))
    while True:
        try:
            opened = detector.scan(engine)
            if any(opened.values()):
                log(logger, logging.INFO, "detector opened incidents", opened=opened)
            if s.delivery_mode == "kafka":
                update_gauges(engine)
        except OperationalError as exc:
            log(logger, logging.WARNING, "detector skipped: database unavailable", error=str(exc)[:200])
        except Exception as exc:  # noqa: BLE001 - detector must not kill the worker
            log(logger, logging.ERROR, "detector error", error=f"{type(exc).__name__}: {exc}"[:300])
        time.sleep(s.detector_interval_s)


if __name__ == "__main__":
    main()
