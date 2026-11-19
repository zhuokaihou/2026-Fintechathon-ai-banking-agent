"""卡片与订阅工具；身份只由服务端提供。卡片操作只生成待本人核对的预览，不生成确认或验证凭证。"""
import json
import re
from typing import Literal

from pydantic import Field, field_validator

from ...domain.time import as_utc, utc_iso, utc_now
from ...schemas.cards import CardView
from ...schemas.subscriptions import SubscriptionView
from ...schemas.nova import StrictModel
from ...models.nova_task import NovaSessionORM
from ..bank import card_service, subscription_service
from ..bank.transfer_service import BankError

MAX_CHAT_CARD_OPERATIONS = 30


class ListArguments(StrictModel):
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=50)


class CardListArguments(ListArguments):
    status: Literal['ACTIVE', 'LOCKED', 'LOST', 'CANCELLED'] | None = None
    card_type: Literal['DEBIT', 'CREDIT'] | None = None
    is_virtual: bool | None = None
    last_four: str | None = Field(default=None, pattern=r'^\d{4}$')


class CardArguments(StrictModel):
    card_id: str | None = Field(default=None, min_length=1, max_length=32)


class CardTransactionArguments(CardArguments):
    approved: bool | None = Field(default=None, description='true 仅看已批准，false 仅看被拒绝；省略为全部')


class SubscriptionListArguments(ListArguments):
    status: Literal['ACTIVE', 'CANCELLED'] | None = None
    keyword: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator('keyword')
    @classmethod
    def valid_keyword(cls, value):
        if value is not None and not value.strip():
            raise ValueError('商户关键词不能为空')
        return value.strip() if value else value


class SubscriptionArguments(StrictModel):
    subscription_id: str | None = Field(default=None, min_length=1, max_length=40)


def masked(value):
    return '****' + re.sub(r'\D', '', value)[-4:]


def envelope(source, data):
    return dict(source=source, data_kind='simulated_bank', currency='CNY', amount_unit='fen',
                as_of=utc_iso(utc_now()), data=data)


def paginate(items, arguments):
    offset = (arguments.page - 1) * arguments.page_size
    return dict(items=items[offset:offset + arguments.page_size], total=len(items),
                page=arguments.page, page_size=arguments.page_size,
                has_more=offset + arguments.page_size < len(items))


async def card_rows(context):
    items = [CardView.model_validate(row).model_dump(mode='json')
             for row in await card_service.list_cards(context.db, user_id=context.user_id)]
    for row in items:
        row['card_number'] = masked(row['card_number'])
        row['account_label'] = masked(row['account_label'])
    return items


async def subscription_rows(context):
    items = [SubscriptionView.model_validate(row).model_dump(mode='json')
             for row in await subscription_service.list_subscriptions(user_id=context.user_id, session=context.db)]
    for row in items:
        row.pop('amount')  # 仅提供分，避免元/分混用。
        row['debit_account_label'] = masked(row['debit_account_label'])
    return items


async def list_cards(arguments, context):
    items = await card_rows(context)
    available_ordinal = lost_ordinal = 0
    for row in items:
        if row['status'] == 'LOST':
            lost_ordinal += 1
            row['lost_card_ordinal'] = lost_ordinal
        else:
            available_ordinal += 1
            row['card_ordinal'] = available_ordinal
    for key in ('status', 'card_type', 'is_virtual'):
        value = getattr(arguments, key)
        if value is not None:
            items = [row for row in items if row[key] == value]
    if arguments.last_four is not None:
        items = [row for row in items if row['card_number'].endswith(arguments.last_four)]
    data = paginate(items, arguments)
    data['filters'] = arguments.model_dump(exclude_none=True, exclude={'page', 'page_size'})
    data['ordinal_rule'] = ('未明确说“挂失的卡”时，第几张卡按未挂失卡的 card_ordinal 从 1 开始计算；'
                            '明确说“第几张挂失的卡”时，按 lost_card_ordinal 计算。序号以本人卡片原始顺序为准。')
    return envelope('cards.list', data)


async def get_card(arguments, context):
    key = arguments.card_id or (context.page.cards.selected_card_id if context.page.cards else None)
    if key is None:
        return dict(error='MISSING_SELECTION', message='请指定卡片 ID，或在卡片页选择一张卡片。')
    row = next((row for row in await card_rows(context) if row['card_id'] == key), None)
    if row is None:
        raise BankError('卡片不存在', 'CARD_NOT_FOUND', 404)
    return envelope('cards.detail', row)


async def list_card_transactions(arguments, context):
    key = arguments.card_id or (context.page.cards.selected_card_id if context.page.cards else None)
    if key is None:
        return dict(error='MISSING_SELECTION', message='请指定卡片 ID，或在卡片页选择一张卡片。')
    rows = await card_service.list_card_authorizations(context.db, user_id=context.user_id, card_id=key)
    items = [dict(authorized_at=utc_iso(as_utc(row['authorized_at'], legacy_utc=True)),
                  merchant=row['merchant'], channel=row['channel'], amount_fen=row['amount_fen'],
                  approved=row['approved'], decline_code=row['decline_code'], message=row['message'])
             for row in rows]
    if arguments.approved is not None:
        items = [row for row in items if row['approved'] == arguments.approved]
    card = next((row for row in await card_rows(context) if row['card_id'] == key), None)
    return envelope('cards.authorizations', dict(
        card_id=key, card_number=card['card_number'] if card else None, items=items, total=len(items),
        scope='最近20笔用卡授权（含被拒绝交易）', filters=arguments.model_dump(exclude_none=True)))


# Bank rule rejections the user can fix by editing values in the chat form.
class CardTaskError(Exception):
    def __init__(self, message: str, code: str, status_code: int = 409):
        self.message, self.code, self.status_code = message, code, status_code
        super().__init__(message)


async def _owned_session(db, user_id: str, session_id: str, *, create: bool = False):
    row = await db.get(NovaSessionORM, session_id, with_for_update=True, populate_existing=True)
    if row is not None and row.user_id != user_id:
        raise CardTaskError('会话不存在', 'SESSION_NOT_FOUND', 404)
    if row is None and create:
        row = NovaSessionORM(session_id=session_id, user_id=user_id, version=0,
                             state={'tasks': []})
        db.add(row)
    return row


async def chat_card_operations(db, user_id: str, state: dict) -> list[dict]:
    """卡片操作任务卡的会话视图；card 是本人与 NOVA 共同读写的统一卡片视图。"""
    from .task_cards.card_operation import bank_cards, card_view, debit_accounts, operation_of
    entries = [{'prefill': {}, 'notice': None, 'action': 'card_set_transaction_limits', **item}
               for item in state.get('card_operations', []) if not item.get('closed')]
    if not entries:
        return []
    cards, accounts = await bank_cards(db, user_id), await debit_accounts(db, user_id)
    by_id = {row['card_id']: row for row in cards}
    views = []
    for entry in entries:
        operation = await operation_of(db, user_id, entry)
        if entry.get('operation_id') and operation is None:
            continue
        views.append({'entry_id': entry['entry_id'], 'origin_request_id': entry['origin_request_id'],
                      'action': entry['action'], 'card_id': entry.get('card_id'), 'bank_card': by_id.get(entry.get('card_id')),
                      'prefill': entry['prefill'], 'notice': entry['notice'], 'operation': operation,
                      'card': card_view(entry, cards, accounts, operation)})
    return views


async def list_subscriptions(arguments, context):
    items = await subscription_rows(context)
    if arguments.status is not None:
        items = [row for row in items if row['status'] == arguments.status]
    if arguments.keyword is not None:
        items = [row for row in items if arguments.keyword.casefold() in row['merchant_name'].casefold()]
    data = paginate(items, arguments)
    active = [row for row in items if row['status'] == 'ACTIVE']
    data['summary'] = dict(active_count=len(active), cancelled_count=sum(row['status'] == 'CANCELLED' for row in items),
        monthly_commitment_fen=sum(row['amount_fen'] for row in active if row['billing_cycle'] == 'MONTHLY' and row['currency'] == 'CNY'),
        scope='filtered_all_pages', basis='ACTIVE / MONTHLY / CNY; planned recurring amount, not actual charges')
    data['filters'] = arguments.model_dump(exclude_none=True, exclude={'page', 'page_size'})
    return envelope('subscriptions.list', data)


async def get_subscription(arguments, context):
    key = arguments.subscription_id or (context.page.subscriptions.selected_subscription_id if context.page.subscriptions else None)
    if key is None:
        return dict(error='MISSING_SELECTION', message='请指定订阅 ID，或在订阅页选择一项订阅。')
    row = next((row for row in await subscription_rows(context) if row['subscription_id'] == key), None)
    if row is None:
        raise BankError('订阅不存在', 'SUBSCRIPTION_NOT_FOUND', 404)
    return envelope('subscriptions.detail', row)


def _subscription_entries(state: dict) -> list[dict]:
    return [dict(item) for item in state.get('subscription_tasks', [])]


async def chat_subscription_tasks(db, user_id: str, state: dict) -> list[dict]:
    """取消订阅任务卡的会话视图；card 是本人与 NOVA 共同读写的统一卡片视图。"""
    from .task_cards.subscription import card_view, subscriptions
    entries = [entry for entry in _subscription_entries(state) if not entry.get('closed')]
    rows = await subscriptions(db, user_id) if entries else []
    by_id = {row['subscription_id']: row for row in rows}
    return [{'entry_id': entry['entry_id'], 'origin_request_id': entry['origin_request_id'],
             'subscription_id': entry.get('subscription_id'), 'subscription': by_id.get(entry.get('subscription_id')),
             'merchant_name_hint': entry.get('merchant_name_hint'), 'card': card_view(entry, rows)}
            for entry in entries]


def card_subscription_tools():
    entries = [
        ('list_cards', CardListArguments, list_cards, '分页查询本人银行卡片，可按状态（ACTIVE/LOCKED/LOST/CANCELLED）、借记/信用、虚拟卡、卡号末四位筛选。返回脱敏卡号、关联账户、信用额度及已用/可用信用额度、交易限额及银行上限、有效期和渠道开关。用户说“第几张卡”时默认按未挂失卡的 card_ordinal 顺序定位，第一张未挂失卡是第一张；只有明确说“第几张挂失的卡”才按 lost_card_ordinal 定位。信用额度不是现金。'),
        ('get_card', CardArguments, get_card, '查询本人卡片详情。省略 card_id 沿用 cards.selected_card_id。未选择先询问；按末四位查询先 list_cards，多个匹配先询问。只读。'),
        ('list_card_transactions', CardTransactionArguments, list_card_transactions, '查询本人某张卡最近20笔用卡授权记录（含被拒绝的交易及拒绝原因，如超限额、渠道关闭、卡片锁定）。省略 card_id 沿用 cards.selected_card_id；按末四位先 list_cards。只读。'),
        ('list_subscriptions', SubscriptionListArguments, list_subscriptions, '分页查询本人订阅，可筛选 ACTIVE/CANCELLED 和商户 keyword。summary 是筛选后所有分页的生效订阅每月预计支出，仅 MONTHLY/CNY，非实际扣款。实际扣费请查询账单流水。'),
        ('get_subscription', SubscriptionArguments, get_subscription, '查询本人订阅详情：商户、周期金额、扣费账户、状态、计划下次扣费、取消时间及识别来源流水。省略 subscription_id 沿用 subscriptions.selected_subscription_id；按商户名先 list_subscriptions，多匹配先询问。不取消、不扣费。'),
    ]
    return {name: {'schema': {'type': 'function', 'function': {
        'name': name, 'description': description, 'parameters': model.model_json_schema()}},
        'arguments': model, 'execute': execute, 'requires_identity': True}
        for name, model, execute, description in entries}


async def offline_reply(message, context, execute):
    if context is None:
        return None
    # 明确账单/流水的历史扣费问题仍交给账单工具；禁止把操作请求伪装成查询。
    operation_text = re.sub(r'已经取消|已取消|取消时间|取消日期|已挂失|挂失时间|挂失日期|已注销|注销时间|已锁定|已补卡', '', message)
    if re.search(r'取消|挂失|扣一下|模拟扣费|执行|修改|调整|申请|解锁|冻结|删除|账单|流水|消费|锁上|锁住|锁卡|锁定(这|该|此|我|卡)|补卡|注销|开通|关闭|打开|关掉|开启|提额|降额|调高|调低|调到|改成|设为', operation_text):
        return None
    domain = 'cards' if re.search(r'卡片|银行卡|信用卡|借记卡|虚拟卡|这张卡', message) else 'subscriptions' if '订阅' in message else None
    if domain is None:
        return None
    detail = bool(re.search(r'这张|这个|选中', message))
    name = ('get_card' if detail else 'list_cards') if domain == 'cards' else ('get_subscription' if detail else 'list_subscriptions')
    arguments = {}
    if not detail:
        if domain == 'cards':
            for word, value in [('信用', 'CREDIT'), ('借记', 'DEBIT')]:
                if word in message:
                    arguments['card_type'] = value
            if '虚拟' in message:
                arguments['is_virtual'] = True
            tail = re.search(r'(?:尾号|末四位)\s*(\d{4})(?!\d)', message)
            if tail:
                arguments['last_four'] = tail[1]
            for word, value in [('锁定', 'LOCKED'), ('正常', 'ACTIVE'), ('挂失', 'LOST'), ('注销', 'CANCELLED')]:
                if word in message:
                    arguments['status'] = value
        elif '已取消' in message:
            arguments['status'] = 'CANCELLED'
        elif re.search(r'生效|有效|每月', message):
            arguments['status'] = 'ACTIVE'
    result = await execute({'function': {'name': name, 'arguments': json.dumps(arguments)}}, context)
    if result.get('error'):
        reply = result['message']
    else:
        data = result['data']
        items = [data] if detail else data['items']
        labels = dict(ACTIVE='生效中', CANCELLED='已取消', LOCKED='已锁定', LOST='已挂失')
        lines = []
        for row in items[:10]:
            if domain == 'cards':
                credit = f"，信用额度 ¥{row['credit_limit_fen'] / 100:,.2f}" if row['credit_limit_fen'] is not None else ''
                lines.append(f"- {row['card_number']}（{row['card_id']}）：{'信用卡' if row['card_type'] == 'CREDIT' else '借记卡'}，{card_service.STATUS_LABELS[row['status']]}，单笔 ¥{row['single_txn_limit_fen'] / 100:,.2f}，单日 ¥{row['daily_txn_limit_fen'] / 100:,.2f}{credit}。")
            else:
                schedule = f"计划下次扣费 {row['next_charge_at']}（UTC）" if row['status'] == 'ACTIVE' else f"取消时间 {row['cancelled_at'] or '未提供'}"
                lines.append(f"- {row['merchant_name']}（{row['subscription_id']}）：¥{row['amount_fen'] / 100:,.2f} {row['currency']} / {row['billing_cycle']}，{labels[row['status']]}，{schedule}。")
        reply = f"模拟银行{'卡片' if domain == 'cards' else '订阅'}：{'详情' if detail else str(data['total']) + ' 项匹配结果'}。\n" + ('\n'.join(lines) or '没有匹配记录。')
        if not detail and (data['has_more'] or len(items) > 10):
            reply += '\n仅展示前10项，更多记录请继续分页查询。'
        if domain == 'subscriptions' and not detail:
            reply += f"\n筛选范围内生效月度人民币订阅预计每月 ¥{data['summary']['monthly_commitment_fen'] / 100:,.2f}，不是已发生扣款。"
    return dict(reply=reply, mode='offline', tool_calls=[dict(name=name, result=result)])
