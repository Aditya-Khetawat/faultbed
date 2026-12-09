"""Fault configuration for simulated infrastructure (ADR-0005).

Every rate is a probability per operation; 0 means the fault never happens and consumes no
choice. Latencies are discrete :class:`LatencyDist` values (ADR-0004).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Literal

from faultbed.core.choices import LatencyDist

CrashMode = Literal["kill", "graceful"]

#: Default per-leg latency of a simulated I/O operation: 1-50 ms in 1 ms steps.
DEFAULT_LATENCY = LatencyDist.uniform(0.001, 0.050, steps=50)


@dataclass(frozen=True)
class IOFaults:
    """Faults common to every simulated I/O operation (see ``Sim.io``)."""

    latency: LatencyDist = DEFAULT_LATENCY
    #: The calling process crashes before the effect is applied.
    crash_before_effect: float = 0.0
    #: The calling process crashes after the effect is applied, before seeing the response.
    crash_after_effect: float = 0.0
    #: The caller gets an error although the effect was applied (network components).
    response_lost: float = 0.0
    crash_mode: CrashMode = "kill"


@dataclass(frozen=True)
class DbFaults(IOFaults):
    """Faults for the simulated SQL database: the shared I/O faults, plus lock contention."""

    #: Virtual seconds to retry SQLITE_BUSY before raising (models sqlite busy_timeout).
    busy_timeout: float = 5.0
    busy_retry: LatencyDist = LatencyDist.uniform(0.001, 0.020, steps=20)  # noqa: RUF009 - immutable


@dataclass(frozen=True)
class HttpFaults(IOFaults):
    """Faults for HTTP calls routed to simulated services."""

    #: The server answers 503 without running the handler.
    error_5xx: float = 0.0


@dataclass(frozen=True)
class QueueFaults(IOFaults):
    """Faults for the simulated message queue (at-least-once delivery)."""

    #: A received message is delivered a second time (as a separate receive).
    duplicate: float = 0.0
    #: A newly sent message is put ahead of older visible messages.
    reorder: float = 0.0


@dataclass(frozen=True)
class WebhookFaults:
    """Faults for webhook deliveries from a simulated provider (at-least-once, retried)."""

    #: The event is delivered a second time, independently (the copies may overlap).
    duplicate: float = 0.0
    #: The delivery is held back by an extra delay, so later events may overtake it.
    reorder: float = 0.0
    reorder_delay: LatencyDist = LatencyDist.uniform(0.5, 30.0, steps=60)  # noqa: RUF009 - immutable
    #: The first attempt is dropped (never reaches the receiver) and retried later.
    drop: float = 0.0
    #: Delay before the first attempt.
    delay: LatencyDist = LatencyDist.uniform(0.0, 0.5, steps=11)  # noqa: RUF009 - immutable
    max_attempts: int = 8
    #: Retry n waits backoff_base * 2**n virtual seconds.
    backoff_base: float = 1.0


@dataclass(frozen=True)
class Faults:
    """Fault settings for every kind of simulated infrastructure.

    All rates default to 0 (no faults). The presets ``faults.webhooks()``, ``faults.crashes()``
    and ``faults.none()`` cover the common cases.
    """

    db: DbFaults = field(default_factory=DbFaults)
    kv: IOFaults = field(default_factory=IOFaults)
    queue: QueueFaults = field(default_factory=QueueFaults)
    http: HttpFaults = field(default_factory=HttpFaults)
    webhooks: WebhookFaults = field(default_factory=WebhookFaults)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, doc: dict[str, Any]) -> Faults:
        def build(tp: type[Any], d: dict[str, Any]) -> Any:
            kwargs: dict[str, Any] = {}
            for f in dataclasses.fields(tp):
                if f.name not in d:
                    continue
                v = d[f.name]
                if isinstance(v, dict) and "values" in v:
                    v = LatencyDist(tuple(v["values"]))
                kwargs[f.name] = v
            return tp(**kwargs)

        return cls(**{name: build(tp, doc.get(name, {})) for name, tp in _FIELD_TYPES.items()})


_FIELD_TYPES: dict[str, type[Any]] = {
    "db": DbFaults,
    "kv": IOFaults,
    "queue": QueueFaults,
    "http": HttpFaults,
    "webhooks": WebhookFaults,
}


# -- presets ---------------------------------------------------------------------------------


def none() -> Faults:
    """Latency only: no crashes, losses, duplicates or reordering."""
    return Faults()


def webhooks(
    *, duplicate: float = 0.2, reorder: float = 0.3, crash: float = 0.05, drop: float = 0.1
) -> Faults:
    """Webhook-heavy services: at-least-once delivery quirks plus worker crashes at I/O."""
    return Faults(
        webhooks=WebhookFaults(duplicate=duplicate, reorder=reorder, drop=drop),
        db=DbFaults(crash_before_effect=crash / 2, crash_after_effect=crash / 2),
        http=HttpFaults(response_lost=crash / 2),
    )


def crashes(rate: float = 0.05) -> Faults:
    """Processes crash at I/O boundaries, before or after the effect."""
    half = rate / 2
    return Faults(
        db=DbFaults(crash_before_effect=half, crash_after_effect=half),
        kv=IOFaults(crash_before_effect=half, crash_after_effect=half),
        queue=QueueFaults(crash_before_effect=half, crash_after_effect=half),
        http=HttpFaults(crash_before_effect=half, crash_after_effect=half),
    )


def replace(faults: Faults, **components: Any) -> Faults:
    """Copy ``faults`` with some components replaced: ``replace(f, db=DbFaults(...))``."""
    return dataclasses.replace(faults, **components)
