"""pytest plugin (registered through the ``pytest11`` entry point): faultbed options."""

from __future__ import annotations

from typing import TYPE_CHECKING

from faultbed.testing import OPTIONS

if TYPE_CHECKING:
    import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("faultbed", "deterministic simulation testing")
    group.addoption(
        "--faultbed-examples",
        type=int,
        default=None,
        help="override the number of Hypothesis examples per @sim_test",
    )
    group.addoption(
        "--faultbed-derandomize",
        action="store_true",
        default=False,
        help="derandomize the search (reproducible in CI; default when $CI is set)",
    )
    group.addoption(
        "--faultbed-dir",
        default=None,
        help="where failure artifacts and reports go (default .faultbed/failures)",
    )
    group.addoption(
        "--faultbed-no-save", action="store_true", default=False, help="do not save failures"
    )
    group.addoption(
        "--faultbed-replay",
        default=None,
        metavar="ARTIFACT",
        help="replay this artifact in the @sim_test it belongs to, instead of searching",
    )


def pytest_configure(config: pytest.Config) -> None:
    OPTIONS.clear()
    OPTIONS.update(
        examples=config.getoption("--faultbed-examples"),
        derandomize=config.getoption("--faultbed-derandomize"),
        dir=config.getoption("--faultbed-dir"),
        no_save=config.getoption("--faultbed-no-save"),
        replay=config.getoption("--faultbed-replay"),
    )
