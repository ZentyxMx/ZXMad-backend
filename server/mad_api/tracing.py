"""Optional OpenTelemetry traces: one span per goal, task, agent, model call, tool call, Action
Gate decision and Safety Guard verdict.

Off unless both hold: the `otel` extra is installed (`uv sync --extra otel`, or the image built
with `MAD_EXTRAS=otel`) and the operator set `MAD_OTEL_ENDPOINT` (an OTLP/HTTP collector, e.g.
`http://jaeger:4318`). Spans carry ids, names, models and decisions only: never prompts, answers,
documents, tool arguments or secrets.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

log = logging.getLogger("mad")

try:  # the optional extra
    from opentelemetry import trace as _otel
except ImportError:  # pragma: no cover - depends on the installation
    _otel = None  # type: ignore[assignment]

_tracer: Any = None
_provider: Any = None


def available() -> bool:
    return _otel is not None


def setup(endpoint: str | None, instance_id: str, role: str, exporter: Any = None) -> bool:
    """Starts exporting spans to `endpoint` (or to `exporter`, in tests). Returns whether
    tracing is on."""
    global _tracer, _provider
    if _otel is None or not (endpoint or exporter):
        if endpoint and _otel is None:
            log.warning("MAD_OTEL_ENDPOINT is set but the `otel` extra is not installed; no traces")
        return False
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    provider = TracerProvider(
        resource=Resource.create({"service.name": "mad", "service.instance.id": instance_id, "mad.role": role})
    )
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces")))
    _provider, _tracer = provider, provider.get_tracer("mad")
    return True


def shutdown() -> None:
    """Sends the spans still buffered and stops tracing."""
    global _tracer, _provider
    if _provider is not None:
        _provider.shutdown()
    _tracer = _provider = None


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[Any]:
    """A span around a block (a no-op without tracing). `None` attributes are left out; call
    `set(s, key=value)` to add results found inside the block."""
    if _tracer is None:
        yield None
        return
    attrs = {f"mad.{k}": _value(v) for k, v in attributes.items() if v is not None}
    with _tracer.start_as_current_span(name, attributes=attrs) as s:
        yield s


def set(s: Any, **attributes: Any) -> None:
    if s is not None:
        for k, v in attributes.items():
            if v is not None:
                s.set_attribute(f"mad.{k}", _value(v))


def _value(v: Any) -> Any:
    return v if isinstance(v, bool | int | float | str) else str(v)
