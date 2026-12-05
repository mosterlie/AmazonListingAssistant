"""运费试算接口 (日本佐川小包)"""
from fastapi import APIRouter, Body, Depends, HTTPException

from server.routers.fulfillment_router import EDIT_DEP
from server.services.freight_service import FreightService

router = APIRouter(prefix="/api/freight", tags=["运费试算"])


@router.get("/tiers", summary="报价档位")
def freight_tiers():
    return {"code": 0, "msg": "ok", "data": FreightService.tiers()}


@router.post("/calc", summary="日本佐川小包运费试算")
def freight_calc(payload: dict = Body(default={}), user: dict = EDIT_DEP):
    try:
        data = FreightService.calc(
            payload.get("length"), payload.get("width"), payload.get("height"),
            payload.get("weight"), bool(payload.get("okinawa")))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "msg": "ok", "data": data}
