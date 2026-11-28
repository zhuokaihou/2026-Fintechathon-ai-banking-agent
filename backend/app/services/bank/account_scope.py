"""Shared bank accounts stay visible across scenes; only explicit sandbox funds are isolated."""
from sqlalchemy import func, select
from ...models.account import AccountORM
from ...models.wealth_research import WealthContextORM


def isolated_account_ids():
    # Legacy contexts remain isolated until explicitly bound by the bank admin.
    return select(WealthContextORM.account_id).where(
        func.coalesce(WealthContextORM.data["account_scope"].as_string(), "isolated") != "shared_bank"
    )


def is_shared(context):
    return context is not None and context.data.get("account_scope") == "shared_bank"


async def wealth_account_query(db, user_id, context):
    accounts = select(AccountORM).where(AccountORM.user_id == user_id)
    if context is None or is_shared(context):
        return accounts.where(AccountORM.account_id.not_in(isolated_account_ids()))

    peers = await db.scalars(select(WealthContextORM).where(WealthContextORM.user_id == user_id))
    run_scope = context.data.get('run_id', context.context_id)
    account_ids = [peer.account_id for peer in peers if peer.data.get('disposable') is True
                   and peer.data.get('run_id', peer.context_id) == run_scope]
    return accounts.where(AccountORM.account_id.in_(account_ids))
