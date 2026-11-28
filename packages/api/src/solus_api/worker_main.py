"""ARQ worker entrypoint (ADR-005). In development, run the connector sync worker with:

    uv run arq solus_api.worker_main.WorkerSettings

In the image the worker is started as the environment's own `arq` with the same argument (the
runbook says how). Requires the runtime env (SOLUS_REDIS_URL, DB, secret store, GitHub OAuth).
Thin glue around `build_worker_settings`; the task/cron logic lives in
`solus_api.connectors.worker`.
"""

import logging

from solus_api.connectors.worker import build_worker_settings
from solus_api.core.config import Settings
from solus_api.core.logging import configure_logging
from solus_api.core.process_guard import guard_process

# Settings' required fields come from the environment at runtime.
_settings = Settings()  # type: ignore[call-arg]
# This module is only the ARQ entry point (`arq solus_api.worker_main.WorkerSettings`), the one
# place a call at import is right: the worker holds the API's environment values. arq imports
# this module before it configures any logging, so the console sink goes on first (the guard's
# lines would otherwise reach Python's last-resort handler: INFO dropped, WARNING a bare message).
configure_logging()
# arq's own log config then gives the `arq` logger its own handler and sets no `propagate`, so
# without this each arq line would print twice (its handler, then the root console sink).
logging.getLogger("arq").propagate = False
guard_process(inspectable=_settings.api_process_inspectable)
WorkerSettings = build_worker_settings(_settings)
