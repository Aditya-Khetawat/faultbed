"""The cookbook (docs/cookbook.md): every recipe passes as written, its bug is found when the
fix is taken out, and every code excerpt in the page is copied exactly from a recipe file."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from faultbed.testing import SimulationFailure

ROOT = Path(__file__).resolve().parents[2]
COOKBOOK = ROOT / "examples" / "cookbook"
DOC = ROOT / "docs" / "cookbook.md"

#: recipe -> (test function, [(fix as written, the same code without the fix)])
UNFIXED: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "test_webhooks": (
        "test_subscription_ends_in_the_providers_state",
        [(" where excluded.updated > subscriptions.updated", "")],
    ),
    "test_queues": (
        "test_every_credit_is_applied_exactly_once",
        [("if claimed.rowcount:", "if True:")],
    ),
    "test_agents": (
        "test_an_order_is_refunded_at_most_once",
        [
            ('f"refund-{order_id}"', 'f"refund-{uuid.uuid4()}"'),
            ("import json\n", "import json\nimport uuid\n"),
        ],
    ),
    "test_fastapi_sqlalchemy": (
        "test_a_coupon_is_never_overspent",
        [
            (
                """            result = await session.execute(
                update(Coupon)
                .where(Coupon.code == code, Coupon.uses_left > 0)
                .values(uses_left=Coupon.uses_left - 1)
            )
            if result.rowcount == 0:  # type: ignore[attr-defined]
                raise HTTPException(409, "coupon used up")""",
                """            coupon = await session.get(Coupon, code)
            if coupon is None or coupon.uses_left <= 0:
                raise HTTPException(409, "coupon used up")
            coupon.uses_left -= 1""",
            )
        ],
    ),
}


def load(name: str, source: str, where: Path) -> Any:
    path = where / f"{name}.py"
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(f"cookbook_{name}_{where.name}", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # SQLAlchemy resolves annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def call(test: Any, tmp_path: Path) -> None:
    fixtures = {"tmp_path": tmp_path} if "tmp_path" in test.__faultbed__.fixtures else {}
    test(request=None, **fixtures)


@pytest.mark.parametrize("recipe", sorted(UNFIXED))
def test_the_bug_is_found_without_the_fix(
    recipe: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # failure artifacts go to ./.faultbed
    source = (COOKBOOK / f"{recipe}.py").read_text(encoding="utf-8")
    test_name, edits = UNFIXED[recipe]
    for fixed, unfixed in edits:
        assert source.count(fixed) == 1, f"{recipe}: the fix {fixed!r} is not in the recipe"
        source = source.replace(fixed, unfixed)
    module = load(recipe, source, tmp_path)
    with pytest.raises(SimulationFailure):
        call(getattr(module, test_name), tmp_path)


def test_every_excerpt_in_the_page_is_from_a_recipe() -> None:
    sources = "\n".join(p.read_text(encoding="utf-8") for p in COOKBOOK.glob("test_*.py"))
    blocks = re.findall(r"```python\n(.*?)```", DOC.read_text(encoding="utf-8"), re.S)
    assert blocks
    for block in blocks:
        assert block.strip("\n") in sources, f"not in examples/cookbook:\n{block}"


@pytest.mark.parametrize("recipe", sorted(UNFIXED))
def test_the_recipe_passes(recipe: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    source = (COOKBOOK / f"{recipe}.py").read_text(encoding="utf-8")
    module = load(recipe, source, tmp_path)
    call(getattr(module, UNFIXED[recipe][0]), tmp_path)
