"""Cookbook: FastAPI + SQLAlchemy (async, on aiosqlite), unmodified (docs/cookbook.md)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import faultbed
from faultbed import Sim


class Base(DeclarativeBase):
    pass


class Coupon(Base):
    __tablename__ = "coupons"
    code: Mapped[str] = mapped_column(primary_key=True)
    uses_left: Mapped[int]


class Redemption(Base):
    __tablename__ = "redemptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str]


def make_app(engine: AsyncEngine) -> FastAPI:
    app = FastAPI()
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    @app.post("/coupons/{code}/redeem")
    async def redeem(code: str) -> dict[str, str]:
        async with sessions() as session, session.begin():
            # Check and decrement in one statement, so two requests cannot both pass.
            result = await session.execute(
                update(Coupon)
                .where(Coupon.code == code, Coupon.uses_left > 0)
                .values(uses_left=Coupon.uses_left - 1)
            )
            if result.rowcount == 0:  # type: ignore[attr-defined]
                raise HTTPException(409, "coupon used up")
            session.add(Redemption(code=code))
        return {"status": "redeemed"}

    return app


@faultbed.sim_test
async def test_a_coupon_is_never_overspent(sim: Sim, tmp_path: Path) -> None:
    db = tmp_path / "shop.sqlite3"
    db.unlink(missing_ok=True)  # every run starts from an empty database
    engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(Coupon.__table__.insert().values(code="WELCOME", uses_left=2))

        api = sim.asgi(lambda: make_app(engine), workers=3)

        async def customer() -> int:
            async with api.client() as http:
                return (await http.post("/coupons/WELCOME/redeem")).status_code

        statuses = await asyncio.gather(*(customer() for _ in range(4)))
        async with engine.connect() as conn:
            used = await conn.scalar(select(func.count()).select_from(Redemption))
        assert used == 2, f"{used} redemptions of a 2-use coupon (responses {statuses})"
        assert sorted(statuses) == [200, 200, 409, 409], statuses
    finally:
        await engine.dispose()
