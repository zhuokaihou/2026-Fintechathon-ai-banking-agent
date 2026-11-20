"""Local operator control over public-market background work."""
import hmac
import os
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.connection import get_db
from ..services.bank.wealth_market import MarketCoverageIncomplete, enabled

router = APIRouter(prefix='/api/v1/wealth/market-maintenance', tags=['wealth'])


def require_maintenance_key(x_market_maintenance_key: str = Header(default='', max_length=256)):
    secret = os.getenv('WEALTH_MARKET_MAINTENANCE_KEY', '')
    key_file = os.getenv('WEALTH_MARKET_MAINTENANCE_KEY_FILE')
    if not secret and key_file:
        try:
            secret = Path(key_file).read_text(encoding='utf-8').strip()
        except OSError:
            pass
    if not enabled() or len(secret) < 32:
        raise HTTPException(404, detail={'code': 'MARKET_CONTROL_UNAVAILABLE', 'message': '当前部署未启用维护入口。'})
    if not hmac.compare_digest(secret.encode(), x_market_maintenance_key.encode()):
        raise HTTPException(403, detail={'code': 'MARKET_CONTROL_DENIED', 'message': '维护口令不正确。'})


class ModeRequest(BaseModel):
    finals_mode: StrictBool


@router.get('', dependencies=[Depends(require_maintenance_key)])
async def read_status(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    return await request.app.state.market_updates.status(db)


@router.put('', dependencies=[Depends(require_maintenance_key)])
async def set_mode(body: ModeRequest, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    runtime = request.app.state.market_updates
    try:
        await runtime.change_mode(body.finals_mode)
    except MarketCoverageIncomplete as error:
        raise HTTPException(409, detail={'code': 'RETURNS_NAV_COVERAGE_INCOMPLETE',
            'message': '持仓收益所需的净值还在补齐，请待校验通过后再开启决赛模式。',
            'coverage': error.coverage}) from error
    return await runtime.status(db)
