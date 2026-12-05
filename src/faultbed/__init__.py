"""faultbed: deterministic simulation testing for async Python services and AI agents."""

__version__ = "0.0.1.dev0"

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
from faultbed.runtime.loop import SimEventLoop
from faultbed.runtime.process import Process, crash_current_process
from faultbed.sim import (
    DeterminismReport,
    Sim,
    SimConfig,
    SimResult,
    check_determinism,
    replay,
    simulate,
)

__all__ = [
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
    "SeededChoices",
    "Sim",
    "SimConfig",
    "SimEventLoop",
    "SimResult",
    "SimulationDeadlock",
    "Trace",
    "UnsupportedInSimulation",
    "__version__",
    "check_determinism",
    "crash_current_process",
    "replay",
    "simulate",
]
