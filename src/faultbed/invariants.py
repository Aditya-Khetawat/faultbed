"""Invariant helpers.

A :class:`Check` is a zero-argument function that raises ``AssertionError`` when violated.
``"always"`` checks run after every loop step that changed durable state or recorded a
side effect; ``"quiescence"`` checks run when ``sim.run_until_quiet()`` reaches quiet and
at the end of the run.

    sim.invariant(at_most_once("refund:order-1"))
    sim.invariant(exactly_once("email:welcome:u1"))
    sim.invariant(monotonic(lambda: sim.db.scalar("select version from sub where id=1")))
    sim.invariant(converges_to(lambda: local_status(), lambda: provider.objects["sub_1"]["status"]))
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True)
class Check:
    """A named invariant: ``fn`` raises ``AssertionError`` when it does not hold.

    ``when="always"`` checks it after every step that changes state; ``"quiescence"`` only
    when the system is quiet (an "eventually" property).
    """

    name: str
    fn: Callable[[], None]
    when: Literal["always", "quiescence"] = "always"


def _effects() -> Any:
    from faultbed.sim import current_sim

    return current_sim().effects


def at_most_once(effect_key: str) -> Check:
    """The side effect ``effect_key`` (recorded with ``sim.effect``) happens at most once."""

    def check() -> None:
        n = _effects()[effect_key]
        assert n <= 1, f"effect {effect_key!r} happened {n} times (at most once allowed)"

    return Check(f"at_most_once({effect_key})", check)


def exactly_once(effect_key: str) -> Check:
    """At quiescence, ``effect_key`` happened exactly once (and never more in between)."""

    def check() -> None:
        n = _effects()[effect_key]
        assert n == 1, f"effect {effect_key!r} happened {n} times (exactly once required)"

    return Check(f"exactly_once({effect_key})", check, when="quiescence")


def monotonic(value: Callable[[], Any], name: str | None = None) -> Check:
    """``value()`` never decreases between checks (``None`` values are ignored)."""
    last: list[Any] = []

    def check() -> None:
        v = value()
        if v is None:
            return
        if last:
            assert v >= last[0], f"value went backwards: {last[0]!r} -> {v!r}"
        last[:] = [v]

    return Check(name or f"monotonic({getattr(value, '__name__', 'value')})", check)


def converges_to(
    actual: Callable[[], Any], expected: Callable[[], Any], name: str | None = None
) -> Check:
    """At quiescence, local state ``actual()`` equals the source of truth ``expected()``."""

    def check() -> None:
        a, e = actual(), expected()
        assert a == e, f"did not converge: local state {a!r} != source of truth {e!r}"

    return Check(name or "converges_to", check, when="quiescence")
