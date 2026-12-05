"""Durable key-value store with compare-and-set and TTL, in virtual time (ADR-0005).

Every call is one ``Sim.io`` operation (latency, crash points). Values must be plain data;
they are stored as given (copy mutable values yourself if you mutate them afterwards).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from faultbed.sim import Sim

_MISSING = object()


class SimKV:
    def __init__(self, sim: Sim) -> None:
        self._sim = sim
        self._data: dict[str, tuple[Any, float | None]] = {}  # key -> (value, expires_at)

    # -- synchronous inspection (for invariants and assertions; not simulated I/O) -----------

    def peek(self, key: str, default: Any = None) -> Any:
        """Read without simulated I/O: for invariants, never for application code."""
        entry = self._live(key)
        return default if entry is None else entry[0]

    def keys(self) -> list[str]:
        return sorted(k for k in self._data if self._live(k) is not None)

    def _live(self, key: str) -> tuple[Any, float | None] | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires = entry[1]
        if expires is not None and self._sim.now >= expires:
            del self._data[key]
            return None
        return entry

    def _expiry(self, ttl: float | None) -> float | None:
        return None if ttl is None else self._sim.now + ttl

    # -- simulated operations --------------------------------------------------------------

    async def get(self, key: str, default: Any = None) -> Any:
        def op() -> Any:
            entry = self._live(key)
            return default if entry is None else entry[0]

        return await self._sim.io("kv.get", op, self._sim.faults.kv)

    async def set(self, key: str, value: Any, *, ttl: float | None = None) -> None:
        def op() -> None:
            self._data[key] = (value, self._expiry(ttl))

        await self._sim.io("kv.set", op, self._sim.faults.kv)

    async def delete(self, key: str) -> bool:
        def op() -> bool:
            existed = self._live(key) is not None
            self._data.pop(key, None)
            return existed

        return await self._sim.io("kv.delete", op, self._sim.faults.kv)

    async def set_if_absent(self, key: str, value: Any, *, ttl: float | None = None) -> bool:
        """Atomically set ``key`` if it does not exist (a lock acquire). True if it was set."""

        def op() -> bool:
            if self._live(key) is not None:
                return False
            self._data[key] = (value, self._expiry(ttl))
            return True

        return await self._sim.io("kv.set_if_absent", op, self._sim.faults.kv)

    async def compare_and_set(
        self, key: str, expected: Any, value: Any, *, ttl: float | None = None
    ) -> bool:
        """Atomically replace ``key`` if its current value equals ``expected`` (missing ==
        ``None``). Setting ``value=None`` deletes the key."""

        def op() -> bool:
            entry = self._live(key)
            current = None if entry is None else entry[0]
            if current != expected:
                return False
            if value is None:
                self._data.pop(key, None)
            else:
                self._data[key] = (value, self._expiry(ttl))
            return True

        return await self._sim.io("kv.compare_and_set", op, self._sim.faults.kv)

    async def incr(self, key: str, amount: int = 1) -> int:
        """Atomic increment (missing keys start at 0)."""

        def op() -> int:
            entry = self._live(key)
            value = (0 if entry is None else int(entry[0])) + amount
            self._data[key] = (value, None if entry is None else entry[1])
            return value

        return await self._sim.io("kv.incr", op, self._sim.faults.kv)
