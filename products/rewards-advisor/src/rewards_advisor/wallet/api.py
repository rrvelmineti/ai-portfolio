"""``POST /v1/wallet`` and ``POST /v1/wallet/curve``.

Pure computation: no database, no model call, no personal data. Because the optimiser is the one
CPU-heavy thing the public demo exposes, the request is bounded (at most 40 spending lines and
5 cards, a 15 second solver limit) and at most two solves run at once. Every response carries the
assumptions the numbers rest on, the even-spend assumption first.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from rewards_advisor.wallet.models import CurvePoint, WalletError, WalletRequest, WalletResult
from rewards_advisor.wallet.solve import optimize_wallet, wallet_curve


def build_wallet_router() -> APIRouter:
    router = APIRouter(prefix="/v1/wallet", tags=["wallet"])
    gate = asyncio.Semaphore(2)

    @router.post("")
    async def wallet(req: WalletRequest) -> WalletResult:
        """The best wallet for a year of spending. Spending is assumed even across the year."""
        async with gate:
            try:
                return await run_in_threadpool(optimize_wallet, req)
            except WalletError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/curve")
    async def curve(
        req: WalletRequest, up_to: int = Query(default=4, ge=1, le=5)
    ) -> list[CurvePoint]:
        """The best wallet for each size 1..up_to, with what each extra card adds."""
        async with gate:
            try:
                return await run_in_threadpool(wallet_curve, req, up_to)
            except WalletError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

    return router
