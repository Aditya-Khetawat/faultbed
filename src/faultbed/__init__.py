"""faultbed: deterministic simulation testing for async Python services and AI agents."""

from faultbed.core.errors import FaultbedError, SimulationDeadlock, UnsupportedInSimulation
from faultbed.core.trace import Trace
from faultbed.runtime.loop import SimEventLoop

__version__ = "0.0.1.dev0"

__all__ = [
    "FaultbedError",
    "SimEventLoop",
    "SimulationDeadlock",
    "Trace",
    "UnsupportedInSimulation",
    "__version__",
]
