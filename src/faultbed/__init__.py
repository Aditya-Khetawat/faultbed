"""faultbed: deterministic simulation testing for async Python services and AI agents."""

__version__ = "0.0.1.dev0"

from faultbed import faults, invariants, llm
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
from faultbed.llm import tool
from faultbed.runtime.loop import SimEventLoop
from faultbed.runtime.process import Process, crash_current_process
from faultbed.search import SearchResult, search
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
from faultbed.testing import SimulationFailure, sim_test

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
    "SearchResult",
    "SeededChoices",
    "Sim",
    "SimConfig",
    "SimEventLoop",
    "SimResult",
    "SimulationDeadlock",
    "SimulationFailure",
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
    "llm",
    "monotonic",
    "replay",
    "search",
    "sim_test",
    "simulate",
    "sweep",
    "tool",
]
