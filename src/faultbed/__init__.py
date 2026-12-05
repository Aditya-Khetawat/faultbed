"""faultbed: deterministic simulation testing for async Python services and AI agents."""

__version__ = "0.0.1.dev0"

from faultbed import faults, invariants
from faultbed.core.artifact import Failure, ReplayArtifact
from faultbed.core.choices import (
    Choice,
    ChoiceSource,
    HypothesisChoices,
    LatencyDist,
    ReplayChoices,
    SeededChoices,
)
from faultbed.core.errors import (
    FaultbedError,
    ReplayDivergence,
    ReplayMismatch,
    SimulationDeadlock,
    UnsupportedInSimulation,
)
from faultbed.core.trace import Trace
from faultbed.invariants import Check, at_most_once, converges_to, exactly_once, monotonic
from faultbed.runtime.loop import SimEventLoop
from faultbed.runtime.process import Process, crash_current_process
from faultbed.sim import (
    DeterminismReport,
    ResponseLost,
    Sim,
    SimConfig,
    SimResult,
    SweepResult,
    check_determinism,
    current_sim,
    replay,
    simulate,
    sweep,
)

__all__ = [
    "Check",
    "Choice",
    "ChoiceSource",
    "DeterminismReport",
    "Failure",
    "FaultbedError",
    "HypothesisChoices",
    "LatencyDist",
    "Process",
    "ReplayArtifact",
    "ReplayChoices",
    "ReplayDivergence",
    "ReplayMismatch",
    "ResponseLost",
    "SeededChoices",
    "Sim",
    "SimConfig",
    "SimEventLoop",
    "SimResult",
    "SimulationDeadlock",
    "SweepResult",
    "Trace",
    "UnsupportedInSimulation",
    "__version__",
    "at_most_once",
    "check_determinism",
    "converges_to",
    "crash_current_process",
    "current_sim",
    "exactly_once",
    "faults",
    "invariants",
    "monotonic",
    "replay",
    "simulate",
    "sweep",
]
