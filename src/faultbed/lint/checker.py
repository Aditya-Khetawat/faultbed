"""``faultbed lint``: an AST checker for sources of nondeterminism (brief §5.11).

Each finding has a code, a ``file:line:col`` and an explanation of why it matters under
deterministic simulation and what to do instead. ``--json`` gives machine-readable output.
Silence a line with ``# faultbed: ignore`` or ``# faultbed: ignore[FB005, FB006]``.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

RULES: dict[str, str] = {
    "FB001": "time.sleep blocks the event loop in real time; under faultbed it raises. "
    "Use `await asyncio.sleep(...)`, which follows virtual time.",
    "FB002": "threads run outside the event loop and cannot be made deterministic; under "
    "faultbed Thread.start raises. Use asyncio tasks (run_in_executor(None, ...) runs inline).",
    "FB003": "subprocesses run real programs outside the simulation; under faultbed they "
    "raise. Fake the command behind an interface.",
    "FB004": "raw sockets bypass simulated I/O; under faultbed connect raises. Use httpx "
    "(routed by faultbed) or a simulated component.",
    "FB005": "module-level random functions share global state; faultbed seeds it, but any "
    "other import order or test changes the sequence. Prefer an explicit random.Random(seed).",
    "FB006": "the current time is evaluated at import time (module level, class body or "
    "default argument), so it is frozen at real time before any simulation starts. "
    "Evaluate it inside the function.",
    "FB007": "a synchronous database or HTTP driver is called inside an async function: it "
    "blocks the event loop and faultbed cannot interleave or fault it. Use an async driver "
    "(or faultbed's sim.db / httpx.AsyncClient).",
    "FB008": "asyncio.get_event_loop() is deprecated outside a running loop and can create "
    "a second loop. Use asyncio.get_running_loop() inside coroutines.",
    "FB009": "binding time.monotonic/perf_counter by name at import time captures the real "
    "clock: faultbed patches the time module attributes (ADR-0002). Use time.monotonic().",
    "FB010": "iterating asyncio.all_tasks() follows memory-address order, which can differ "
    "between runs. Track the tasks you need in a list.",
}

_SLEEP = {("time", "sleep")}
_THREAD = {
    ("threading", "Thread"),
    ("threading", "Timer"),
    ("concurrent.futures", "ThreadPoolExecutor"),
}
_SUBPROCESS = {
    ("subprocess", name) for name in ("run", "Popen", "call", "check_call", "check_output")
} | {("os", "system"), ("os", "popen")}
_SOCKET = {("socket", "socket"), ("socket", "create_connection")}
_RANDOM_FUNCS = {
    "random",
    "randint",
    "randrange",
    "choice",
    "choices",
    "shuffle",
    "sample",
    "uniform",
    "getrandbits",
    "gauss",
    "triangular",
    "betavariate",
    "expovariate",
}
_NOW = {
    ("time", "time"),
    ("time", "time_ns"),
    ("time", "monotonic"),
    ("time", "perf_counter"),
    ("datetime.datetime", "now"),
    ("datetime.datetime", "utcnow"),
    ("datetime.date", "today"),
    ("datetime", "now"),
    ("datetime", "utcnow"),
    ("date", "today"),
}
_SYNC_DRIVERS = {
    ("sqlite3", "connect"),
    ("psycopg2", "connect"),
    ("psycopg", "connect"),
    ("pymysql", "connect"),
    ("MySQLdb", "connect"),
    ("redis", "Redis"),
    ("requests", "get"),
    ("requests", "post"),
    ("requests", "put"),
    ("requests", "delete"),
    ("requests", "request"),
    ("urllib.request", "urlopen"),
}
_CAPTURED_CLOCKS = {"monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns"}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    col: int
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}:{self.col}: {self.code} {self.message}"


class _Checker(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.findings: list[Finding] = []
        self.aliases: dict[str, str] = {}  # local name -> dotted origin ("time.sleep", "random")
        self.async_depth = 0
        self.function_depth = 0

    # -- names ----------------------------------------------------------------------------

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.aliases[alias.asname or alias.name.split(".")[0]] = (
                alias.name if alias.asname else alias.name.split(".")[0]
            )
            if alias.name == "threading":
                self._add(node, "FB002")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        for alias in node.names:
            self.aliases[alias.asname or alias.name] = f"{module}.{alias.name}"
            if module == "time" and alias.name in _CAPTURED_CLOCKS:
                self._add(node, "FB009")
        self.generic_visit(node)

    def _resolve(self, node: ast.expr) -> tuple[str, str] | None:
        """``module.attr`` origin of a call target, resolving imports and aliases."""
        if isinstance(node, ast.Attribute):
            base = self._dotted(node.value)
            if base is None:
                return None
            origin = self.aliases.get(base.split(".")[0], base.split(".")[0])
            rest = base.split(".")[1:]
            return (".".join([origin, *rest]), node.attr)
        if isinstance(node, ast.Name) and node.id in self.aliases:
            origin = self.aliases[node.id]
            if "." in origin:
                module, _, attr = origin.rpartition(".")
                return (module, attr)
        return None

    def _dotted(self, node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            base = self._dotted(node.value)
            return None if base is None else f"{base}.{node.attr}"
        return None

    # -- scopes -----------------------------------------------------------------------------

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._defaults(node.args)
        self.function_depth += 1
        outer_async, self.async_depth = self.async_depth, 0  # a sync def is its own scope
        self.generic_visit_body(node)
        self.async_depth = outer_async
        self.function_depth -= 1

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._defaults(node.args)
        self.function_depth += 1
        self.async_depth += 1
        self.generic_visit_body(node)
        self.async_depth -= 1
        self.function_depth -= 1

    def generic_visit_body(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for stmt in node.body:
            self.visit(stmt)
        for deco in node.decorator_list:
            self.visit(deco)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.function_depth += 1
        self.generic_visit(node)
        self.function_depth -= 1

    def _defaults(self, args: ast.arguments) -> None:
        for default in [*args.defaults, *(d for d in args.kw_defaults if d is not None)]:
            for call in ast.walk(default):
                if isinstance(call, ast.Call) and self._resolve(call.func) in _NOW:
                    self._add(call, "FB006")

    # -- calls --------------------------------------------------------------------------------

    def visit_Call(self, node: ast.Call) -> None:
        target = self._resolve(node.func)
        if target is not None:
            if target in _SLEEP:
                self._add(node, "FB001")
            elif target in _THREAD:
                self._add(node, "FB002")
            elif target in _SUBPROCESS:
                self._add(node, "FB003")
            elif target in _SOCKET:
                self._add(node, "FB004")
            elif target[0] == "random" and target[1] in _RANDOM_FUNCS:
                self._add(node, "FB005")
            elif target in _NOW and self.function_depth == 0:
                self._add(node, "FB006")
            elif target in _SYNC_DRIVERS and self.async_depth > 0:
                self._add(node, "FB007")
            elif target == ("asyncio", "get_event_loop"):
                self._add(node, "FB008")
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self._check_all_tasks(node.iter)
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self._check_all_tasks(node.iter)
        self.generic_visit(node)

    def _check_all_tasks(self, it: ast.expr) -> None:
        if isinstance(it, ast.Call) and self._resolve(it.func) == ("asyncio", "all_tasks"):
            self._add(it, "FB010")

    def _add(self, node: ast.AST, code: str) -> None:
        self.findings.append(
            Finding(
                self.path,
                getattr(node, "lineno", 0),
                getattr(node, "col_offset", 0) + 1,
                code,
                RULES[code],
            )
        )


_IGNORE = re.compile(r"#\s*faultbed:\s*ignore(?:\[([A-Z0-9,\s]+)\])?")


def _ignored(lines: list[str], finding: Finding) -> bool:
    if not 0 < finding.line <= len(lines):
        return False
    match = _IGNORE.search(lines[finding.line - 1])
    if match is None:
        return False
    codes = match.group(1)
    return codes is None or finding.code in {c.strip() for c in codes.split(",")}


def check_source(source: str, path: str = "<string>") -> list[Finding]:
    tree = ast.parse(source, filename=path)
    checker = _Checker(path)
    checker.visit(tree)
    lines = source.splitlines()
    kept = [f for f in set(checker.findings) if not _ignored(lines, f)]
    return sorted(kept, key=lambda f: (f.line, f.col, f.code))


def _files(paths: Iterable[str | Path]) -> Iterator[Path]:
    for p in map(Path, paths):
        if p.is_dir():
            yield from sorted(
                f for f in p.rglob("*.py") if not any(part.startswith(".") for part in f.parts)
            )
        elif p.suffix == ".py":
            yield p


def check_paths(paths: Iterable[str | Path]) -> list[Finding]:
    findings: list[Finding] = []
    for file in _files(paths):
        try:
            source = file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        try:
            findings.extend(check_source(source, file.as_posix()))
        except SyntaxError as exc:
            findings.append(
                Finding(file.as_posix(), exc.lineno or 0, 1, "FB000", f"syntax error: {exc.msg}")
            )
    return findings


def to_json(findings: list[Finding]) -> str:
    return json.dumps([asdict(f) for f in findings], indent=1)
