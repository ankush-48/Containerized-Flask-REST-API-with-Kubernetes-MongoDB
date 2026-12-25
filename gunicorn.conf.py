"""One process per pod: Kubernetes does the scaling, and metrics stay simple and correct."""

from typing import Any

from prometheus_client import start_http_server

from task_api.config import Settings

bind = "0.0.0.0:8000"
workers = 1
worker_class = "gthread"
threads = 8
timeout = 30
# Shorter than the pod's grace period, so requests in progress can finish during a rollout.
graceful_timeout = 20
keepalive = 5
# The heartbeat file must not block on a disk; the root file system is read-only anyway.
worker_tmp_dir = "/dev/shm"  # noqa: S108
accesslog = None
control_socket_disable = True


def post_worker_init(worker: Any) -> None:
    """Metrics use their own port, which the Service does not publish."""
    start_http_server(Settings().metrics_port, registry=worker.wsgi.extensions["metrics"])
