"""Exceptions raised by faultbed."""

from __future__ import annotations


class FaultbedError(Exception):
    """Base class for faultbed errors."""


class UnsupportedInSimulation(FaultbedError, RuntimeError):
    """The code under test used something the simulation cannot make deterministic.

    Examples: a real socket, a subprocess, a signal handler, a thread-pool executor.
    """


class SimulationDeadlock(FaultbedError, RuntimeError):
    """Nothing is ready and no timer is pending, but the simulation has not finished.

    On a real event loop the program would hang forever at this point.
    """
