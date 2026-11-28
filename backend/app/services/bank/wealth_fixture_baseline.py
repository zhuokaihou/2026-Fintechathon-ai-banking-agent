"""Frozen, explicitly authored disposable opening fixtures; never copy a live round on reset."""
from copy import deepcopy
from datetime import date, datetime
from sqlalchemy import select
from ...models import AccountORM, TransactionORM
from ...models.wealth import (WealthOrderORM, WealthLotORM, WealthCashHoldORM,
    WealthUnitHoldORM, WealthSettlementORM)
from ...domain.wealth_synthetic import fingerprint

MODELS = (WealthOrderORM, WealthLotORM, WealthCashHoldORM, WealthUnitHoldORM,
          WealthSettlementORM, TransactionORM)
VERSION = 'disposable-opening-v1'


def encode(row):
    return {column.key: value.isoformat() if isinstance(value, (date, datetime)) else deepcopy(value)
            for column in row.__table__.columns for value in [getattr(row, column.key)]}


async def freeze(db, context):
    """Admin fixture creator calls once, before the account is exposed for interaction."""
    orders = list(await db.scalars(select(WealthOrderORM).where(WealthOrderORM.account_id == context.account_id)))
    lots = list(await db.scalars(select(WealthLotORM).where(WealthLotORM.account_id == context.account_id)))
    ids = [row.operation_id for row in orders]
    rows = [orders, lots]
    rows.extend([list(await db.scalars(select(model).where(model.operation_id.in_(ids))))
                 for model in (WealthCashHoldORM, WealthUnitHoldORM, WealthSettlementORM)])
    rows.append(list(await db.scalars(select(TransactionORM).where(TransactionORM.account_id == context.account_id))))
    account = await db.get(AccountORM, context.account_id)
    base = {'schema': VERSION, 'cash_fen': account.balance_fen, 'business_at': context.data['business_at'],
            'tables': {model.__tablename__: [encode(row) for row in values] for model, values in zip(MODELS, rows)}}
    context.data = {**context.data, 'fixture_baseline': base, 'fixture_version': VERSION+':'+fingerprint(base)}


