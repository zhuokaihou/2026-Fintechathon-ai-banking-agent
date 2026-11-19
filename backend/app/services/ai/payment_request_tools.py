"""现有收款申请的只读查询与会话视图；处理申请的任务卡在 task_cards.payment_request，执行仍走银行接口。"""
from datetime import datetime
from typing import Literal

from pydantic import Field

from ...schemas.nova import StrictModel
from ..bank import payment_request_service
from .task_cards.payment_request import PaymentRequestFilters, _matching_any


class ListPaymentRequestsArguments(StrictModel):
    role: Literal['all', 'incoming', 'outgoing'] = Field(default='all', description=(
        'incoming 别人向本人发起的申请；outgoing 本人发出的申请；all 两个方向'))
    name: str | None = Field(default=None, min_length=1, max_length=100, description='对方姓名，精确匹配')
    amount_fen: int | None = Field(default=None, ge=1, description='申请金额，整数分，精确匹配')
    created_from: datetime | None = Field(default=None, description='创建时间下界（含），须带时区')
    created_to: datetime | None = Field(default=None, description='创建时间上界（含），须带时区')


async def list_payment_requests(arguments: ListPaymentRequestsArguments, context) -> dict:
    items = await payment_request_service.list_payment_requests(user_id=context.user_id, role=arguments.role)
    filters = PaymentRequestFilters.model_validate(arguments.model_dump(exclude={'role'}))
    selected = _matching_any(items, filters, context.user_id)
    return {'source': 'bank.payment_requests', 'role': arguments.role, 'total': len(selected), 'items': selected}


async def chat_payment_request_tasks(db, user_id: str, state: dict) -> list[dict]:
    """收款申请任务卡的会话视图；card 是本人与 NOVA 共同读写的统一卡片视图。"""
    from .task_cards.payment_request import _owned, card_view, payer_accounts
    entries = [entry for entry in state.get('payment_request_tasks') or [] if not entry.get('closed')]
    if not entries:
        return []
    from .task_cards.payment_request import _requests
    by_id = await _requests(user_id)
    accounts = await payer_accounts(db, user_id)
    return [{'entry_id': entry['entry_id'], 'origin_request_id': entry['origin_request_id'], 'action': entry['action'],
             'requests': [by_id[key] for key in entry['payment_request_ids']
                          if key in by_id and _owned(by_id[key], entry['action'], user_id)],
             'card': card_view(entry, by_id, accounts, user_id)}
            for entry in entries]
