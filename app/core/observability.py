import json
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import perf_counter
from uuid import uuid4

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from starlette.datastructures import MutableHeaders


HTTP_REQUESTS = Counter("dispatch_http_requests", "Completed HTTP requests", ["method", "route", "status"])
HTTP_DURATION = Histogram("dispatch_http_request_duration_seconds", "HTTP request duration", ["method", "route"])
HTTP_ACTIVE = Gauge("dispatch_http_requests_in_progress", "In-progress HTTP requests")
CACHE_REQUESTS = Counter("dispatch_cache_requests", "Initial cache lookup results", ["result"])
CACHE_FAILURES = Counter("dispatch_cache_failures", "Cache operation failures", ["operation"])
RATE_LIMIT = Counter("dispatch_rate_limit_requests", "Rate limiter outcomes", ["limiter", "result"])
OUTBOX_RESULTS = Counter("dispatch_outbox_results", "Committed outbox publication outcomes", ["result"])
OUTBOX_TRANSPORT_FAILURES = Counter("dispatch_outbox_transport_failures", "Outbox relay broker connection failures")
OUTBOX_LATENCY = Histogram(
    "dispatch_outbox_publication_delay_seconds", "Time from outbox creation to publication",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 15, 30, 60, 300),
)
KAFKA_RESULTS = Counter("dispatch_kafka_records", "Records by committed offset outcome", ["worker", "result"])
KAFKA_RETRIES = Counter("dispatch_kafka_retries", "Transient Kafka record processing retries", ["worker"])
KAFKA_DURATION = Histogram("dispatch_kafka_processing_seconds", "Record processing including retries and offset commit", ["worker"])
KAFKA_LAG = Gauge("dispatch_kafka_partition_lag", "Broker end offset minus group committed offset", ["worker", "partition"])
ASSIGNMENT_RESULTS = Counter("dispatch_delivery_assignment_results", "Delivery assignment outcomes", ["source", "result"])
ASSIGNMENT_LATENCY = Histogram("dispatch_delivery_assignment_seconds", "Successful assignment attempt duration", ["source"])
TRACKING_ACTIVE = Gauge("dispatch_tracking_connections", "Accepted WebSocket tracking connections")
TRACKING_FAILURES = Counter("dispatch_tracking_failures", "Tracking failures", ["operation"])

logger = logging.getLogger(__name__)
LOG_FIELDS = ("request_id", "method", "route", "status", "duration_ms", "order_id", "event_id", "worker",
              "partition", "offset", "outcome")
HTTP_METHODS = {"GET", "POST", "PATCH", "DELETE", "PUT", "HEAD", "OPTIONS", "CONNECT", "TRACE"}
current_request_id = ContextVar("dispatch_request_id", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record):
        fields = {name: getattr(record, name) for name in LOG_FIELDS if hasattr(record, name)}
        if current_request_id.get():
            fields.setdefault("request_id", current_request_id.get())
        return json.dumps({
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname, "logger": record.name, "message": record.getMessage(),
            **fields,
        })


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(lambda record: record.name != "uvicorn.error.dispatch.cache" or record.levelno >= logging.WARNING)
    for name in ("app", "uvicorn.error.dispatch"):
        application_logger = logging.getLogger(name)
        application_logger.handlers[:] = [handler]
        application_logger.setLevel(logging.INFO)
        application_logger.propagate = False
    logging.getLogger("uvicorn.access").disabled = True


class HttpObservationMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/metrics":
            await self.app(scope, receive, send)
            return
        request_id = uuid4().hex
        method = scope["method"] if scope["method"] in HTTP_METHODS else "OTHER"
        status = 500
        started = perf_counter()
        request_context = current_request_id.set(request_id)

        async def observe_start(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        with HTTP_ACTIVE.track_inprogress():
            try:
                await self.app(scope, receive, observe_start)
            finally:
                route = getattr(scope.get("route"), "path", None) or "unmatched"
                duration = perf_counter() - started
                HTTP_REQUESTS.labels(method, route, str(status)).inc()
                HTTP_DURATION.labels(method, route).observe(duration)
                if status >= 400 or method in {"POST", "PATCH", "DELETE"}:
                    logger.info("http_request", extra={
                        "request_id": request_id, "method": method, "route": route,
                        "status": status, "duration_ms": round(duration * 1000, 2),
                    })
                current_request_id.reset(request_context)


def metrics_authorized(header: str | None) -> bool:
    token = os.getenv("DISPATCH_METRICS_TOKEN")
    return bool(token and header and compare_digest(header.encode(), f"Bearer {token}".encode()))


@contextmanager
def worker_metrics():
    """Expose this process's registry on an opt-in dedicated port."""
    port = os.getenv("DISPATCH_WORKER_METRICS_PORT")
    if not port:
        yield
        return
    if not os.getenv("DISPATCH_METRICS_TOKEN"):
        logger.warning("Worker metrics disabled because no scrape token is configured")
        yield
        return

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
            elif not metrics_authorized(self.headers.get("Authorization")):
                self.send_error(403)
            else:
                body = generate_latest()
                self.send_response(200)
                self.send_header("Content-Type", CONTENT_TYPE_LATEST)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *_args):
            pass

    try:
        server = ThreadingHTTPServer((os.getenv("DISPATCH_WORKER_METRICS_HOST", "127.0.0.1"), int(port)), Handler)
    except (OSError, ValueError):
        logger.warning("Worker metrics port unavailable")
        yield
        return
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
