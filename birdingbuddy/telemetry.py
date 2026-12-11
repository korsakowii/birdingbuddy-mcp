"""Optional OpenTelemetry tracing for the report-generation path (#661 slice).

Design goals:
- No-op unless ``OTEL_EXPORTER_OTLP_ENDPOINT`` is configured.
- Never fail a user request: setup and export errors are swallowed.
- No hard dependency at import time — if the OpenTelemetry packages are not
  installed the module degrades to a no-op tracer so the app still boots.
- OTLP exporter (works with Honeycomb, Grafana, or any OTLP-compatible backend).
- ``service.name = birdingbuddy-api`` (leaves room for future worker/web services).

Attribute derivation lives in the dependency-free ``telemetry_attributes`` module;
this module owns only SDK setup and applying attributes to spans.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Optional

from birdingbuddy.telemetry_attributes import (
    REQUEST_ID_ATTRIBUTE,
    duration_bucket,
    report_span_attributes,
)

# Extra child-span attributes a caller may pass (already-safe, pre-derived count
# buckets only). Anything outside this set is dropped — never raw text.
_ALLOWED_PHASE_ATTRS = frozenset({
    "app.ebird.cache.outcome",
    "app.ebird.endpoint_class",
    "app.ebird.http_status_class",
    "app.ebird.result_count.bucket",
    "app.ebird.source",
    "app.ebird.timeout_retry.outcome",
    "app.wishlist.bucket",
    "app.life_list.bucket",
    "app.hotspot.bucket",
    "app.species.bucket",
    "app.report.wishlist.count",
    "app.report.wishlist.matched_count",
    "app.report.wishlist.unmatched_count",
    "app.report.candidate.count",
    "app.report.cache.hit",
    "app.weather.provider",
    "app.weather.http_status",
    "app.weather.cache_status",
    "app.weather.stale",
    "app.richness_store.requested_records.bucket",
    "app.richness_store.backend_reads.bucket",
    "app.richness_store.backend.outcome",
    "app.richness_store.read_mode",
    "app.richness_snapshot.outcome",
    "app.richness_snapshot.fallback_reason",
    "app.richness_snapshot.bytes.bucket",
    "app.richness_snapshot.requested_records.bucket",
    "app.richness_snapshot.updated_records.bucket",
    "app.richness_snapshot.record_count.bucket",
})

logger = logging.getLogger(__name__)

SERVICE_NAME = "birdingbuddy-api"
OTLP_ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_ENDPOINT"
OTLP_HEADERS_ENV = "OTEL_EXPORTER_OTLP_HEADERS"
OTEL_SERVICE_NAME_ENV = "OTEL_SERVICE_NAME"
RENDER_INSTANCE_ID_ENV = "RENDER_INSTANCE_ID"

try:  # OpenTelemetry is an optional dependency.
    from opentelemetry import trace as _otel_trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.trace import Status, StatusCode

    _OTEL_AVAILABLE = True
except Exception:  # pragma: no cover - exercised only when otel is absent
    _otel_trace = None
    _OTEL_AVAILABLE = False

_TRACING_CONFIGURED = False

# Bound only from the server-issued Web report ID, never from request headers.
web_report_request_id: ContextVar[str | None] = ContextVar(
    "web_report_request_id", default=None
)


class _NoopSpan:
    """Minimal span used when tracing is disabled or otel is unavailable."""

    def set_attribute(self, *_args, **_kwargs) -> None:  # noqa: D401
        return None

    def set_status(self, *_args, **_kwargs) -> None:
        return None


class _NoopTracer:
    @contextmanager
    def start_as_current_span(self, _name, *_args, **_kwargs):
        yield _NoopSpan()


_NOOP_TRACER = _NoopTracer()


def otlp_endpoint_configured() -> bool:
    return bool(os.environ.get(OTLP_ENDPOINT_ENV, "").strip())


def service_name() -> str:
    return os.environ.get(OTEL_SERVICE_NAME_ENV, "").strip() or SERVICE_NAME


def otlp_readiness_status() -> Dict[str, Any]:
    """Return a sanitized OTLP readiness snapshot for health/readback.

    This intentionally exposes only booleans and the configured service name.
    It never returns endpoint URLs, header names, header values, tokens, or
    certificates.
    """
    endpoint_configured = otlp_endpoint_configured()
    headers_configured = bool(os.environ.get(OTLP_HEADERS_ENV, "").strip())
    service_name_configured = bool(os.environ.get(OTEL_SERVICE_NAME_ENV, "").strip())
    configured_service_name = service_name()
    return {
        "service_name": configured_service_name,
        "export_enabled": bool(
            endpoint_configured and headers_configured and service_name_configured
        ),
        "endpoint_configured": endpoint_configured,
        "headers_configured": headers_configured,
    }


def otlp_config_status() -> Dict[str, Any]:
    """Return legacy health telemetry status plus release-readiness fields."""
    status = otlp_readiness_status()
    return {
        **status,
        "otel_available": _OTEL_AVAILABLE,
    }


def setup_tracing() -> bool:
    """Configure OTLP tracing when an endpoint is set. Idempotent, never raises.

    Returns True when a real exporter is installed, False for the no-op path.
    """
    global _TRACING_CONFIGURED
    if _TRACING_CONFIGURED:
        return True
    if not otlp_endpoint_configured():
        return False
    if not _OTEL_AVAILABLE:
        logger.warning(
            "%s is set but OpenTelemetry packages are not installed; "
            "tracing disabled.",
            OTLP_ENDPOINT_ENV,
        )
        return False
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        configured_service_name = service_name()
        resource_attributes = {"service.name": configured_service_name}
        # Distinguish instance lifetimes so capacity panels never sum memory
        # across restarts or replicas (#2782). Render sets this per instance.
        instance_id = os.environ.get(RENDER_INSTANCE_ID_ENV, "").strip()
        if instance_id:
            resource_attributes["service.instance.id"] = instance_id
        resource = Resource.create(resource_attributes)
        provider = TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        _otel_trace.set_tracer_provider(provider)
        _TRACING_CONFIGURED = True
        logger.info(
            "OpenTelemetry tracing enabled (service.name=%s).",
            configured_service_name,
        )
        return True
    except Exception as exc:  # never break boot on telemetry setup
        logger.warning("OpenTelemetry setup failed; tracing disabled: %s", exc)
        return False


def get_tracer():
    """Return a tracer. No-op tracer when otel is unavailable."""
    if not _OTEL_AVAILABLE:
        return _NOOP_TRACER
    return _otel_trace.get_tracer("birdingbuddy.report")


def current_span_context():
    try:
        if _OTEL_AVAILABLE:
            context = _otel_trace.get_current_span().get_span_context()
            if context.is_valid:
                return context
    except Exception:
        pass  # Optional trace linkage must not prevent report preparation.
    return None


@contextmanager
def goal_retry_span(request_id, origin, attempt):
    # A later execution gets its own span and links back to the report, whose
    # response and root span may already have ended.
    if request_id is None:
        yield
        return
    token = web_report_request_id.set(request_id)
    stack = ExitStack()
    try:
        try:
            stack.enter_context(get_tracer().start_as_current_span(
                "report.goal_continuation.retry",
                attributes={
                    REQUEST_ID_ATTRIBUTE: request_id,
                    "app.report.attempt": attempt,
                },
                links=[_otel_trace.Link(origin)] if _OTEL_AVAILABLE and origin else None,
                record_exception=False,
                set_status_on_exception=False,
            ))
        except Exception:
            pass  # Trace setup is best effort; the business body runs once.
        yield
    finally:
        try:
            # Close only the tracing scope, not the business exception. Never
            # let a tracing cleanup failure replace a result or cancellation.
            stack.close()
        except Exception:
            pass
        finally:
            web_report_request_id.reset(token)


def record_report_span(span, **kwargs: Any) -> None:
    """Apply privacy-safe attributes (and error status) to ``span``.

    Swallows every error: telemetry must never affect the report response.
    """
    try:
        attributes: Dict[str, Any] = report_span_attributes(**kwargs)
        for key, value in attributes.items():
            span.set_attribute(key, value)
        if _OTEL_AVAILABLE and kwargs.get("outcome") != "success":
            span.set_status(Status(StatusCode.ERROR))
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("record_report_span suppressed error: %s", exc)


def _apply_phase_attributes(span, phase, ok, err_type, started_at, attrs) -> None:
    try:
        span.set_attribute("app.report.phase", phase)
        span.set_attribute("app.report.phase.success", ok)
        if started_at is not None:
            elapsed_ms = (time.monotonic() - started_at) * 1000
            span.set_attribute(
                "app.report.phase.duration_bucket", duration_bucket(elapsed_ms)
            )
        if attrs:
            for key, value in attrs.items():
                if key in _ALLOWED_PHASE_ATTRS:
                    span.set_attribute(key, value)
        if not ok and err_type:
            span.set_attribute("app.report.error_type", err_type)
            if _OTEL_AVAILABLE:
                span.set_status(Status(StatusCode.ERROR))
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("_apply_phase_attributes suppressed error: %s", exc)


@contextmanager
def report_phase_span(phase: str, *, attrs: Optional[Dict[str, Any]] = None):
    """Child span for one report phase, nested under the active root span.

    Privacy-safe by construction: automatic exception recording/status are
    disabled (no raw ``exception.message`` / stacktrace ever exported); only
    allowlisted ``app.*`` attributes are set. No-ops safely when OTel is not
    configured or not installed, and telemetry faults never affect the request —
    but a business exception raised inside the block still propagates unchanged.
    """
    started_at = time.monotonic()
    ok = True
    err_type = None
    with get_tracer().start_as_current_span(
        "report.%s" % phase,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            ok = False
            err_type = type(exc).__name__
            raise
        finally:
            _apply_phase_attributes(span, phase, ok, err_type, started_at, attrs)


def record_report_phase_observation(
    phase: str,
    *,
    started_epoch_ns: int,
    ended_epoch_ns: int,
    attrs: Optional[Dict[str, Any]] = None,
    success: bool = True,
    error_type: Optional[str] = None,
) -> tuple[int, int] | None:
    """Record an aggregate child span for concurrently observed work.

    Use only when a normal context manager would require high-cardinality spans
    or restructuring the measured work. The caller supplies already-observed
    wall-clock bounds; attributes still pass through the same allowlist as
    report_phase_span(). Return the sampled span's IDs for an existing log join.
    """
    try:
        start = int(started_epoch_ns)
        end = int(ended_epoch_ns)
        if end < start:
            end = start
        duration_ms = (end - start) / 1_000_000
        span = get_tracer().start_span(
            "report.%s" % phase,
            start_time=start,
            record_exception=False,
            set_status_on_exception=False,
        )
        try:
            span.set_attribute("app.report.phase", phase)
            span.set_attribute("app.report.phase.success", success)
            span.set_attribute(
                "app.report.phase.duration_bucket", duration_bucket(duration_ms)
            )
            if not success:
                if error_type in {"BackendReadError", "DecodeError"}:
                    span.set_attribute("app.report.error_type", error_type)
                if _OTEL_AVAILABLE:
                    span.set_status(Status(StatusCode.ERROR))
            if attrs:
                for key, value in attrs.items():
                    if key in _ALLOWED_PHASE_ATTRS:
                        span.set_attribute(key, value)
            if span.is_recording():
                context = span.get_span_context()
                if context.is_valid and context.trace_flags.sampled:
                    return context.trace_id, context.span_id
        finally:
            span.end(end_time=end)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("record_report_phase_observation suppressed error: %s", exc)
    return None


def reset_for_tests() -> None:
    """Test helper: clear the idempotency latch so setup can be re-exercised."""
    global _TRACING_CONFIGURED
    _TRACING_CONFIGURED = False
