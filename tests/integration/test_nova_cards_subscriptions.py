"""NOVA 卡片/订阅：页面事实一致、身份隔离、查询只读、卡片操作仅生成预览和上下文闭环。"""
import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from tests.integration.test_cards import db, client, headers
from backend.app.models import AccountORM, CardORM, CardOperationORM, SubscriptionORM
from backend.app.schemas.nova import PageContext, CardContext, SubscriptionContext
from backend.app.services.ai import nova, nova_runtime
from backend.app.services.ai.skill_registry import load_skill
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.services.bank import card_service, subscription_service


def call(name, arguments=None):
    return {'function': {'name': name, 'arguments': json.dumps(arguments or {})}}


def context(db, page='home', **fields):
    return ToolContext('U1', db, PageContext(page=page, **fields))


async def seed_subscriptions(db):
    for key, user, account, status, amount in [('S1', 'U1', 'A1', 'ACTIVE', 2500), ('S2', 'U1', 'A1', 'CANCELLED', 9900), ('S3', 'U2', 'A3', 'ACTIVE', 8000), ('S4', 'U1', 'A1', 'ACTIVE', 1500)]:
        db.add(SubscriptionORM(subscription_id=key, user_id=user, debit_account_id=account,
            merchant_name='音乐会员' if key != 'S4' else '云盘会员', amount_fen=amount,
            currency='CNY', billing_cycle='MONTHLY', next_charge_at=datetime(2026, 10, 12, tzinfo=timezone.utc),
            status=status, state_version=1, cancelled_at=datetime(2026, 10, 1, tzinfo=timezone.utc) if status == 'CANCELLED' else None))
    await db.commit()


@pytest.mark.asyncio
async def test_cards_equal_page_masked_and_filters(db):
    card = await db.get(CardORM, 'C1')
    card.card_number = '6222000012340001'
    (await db.get(AccountORM, 'A1')).card_number = '6222000099990001'
    await db.commit()
    result = await nova.execute_tool(call('list_cards', {'page_size': 1}), context(db))
    assert result['data']['total'] == 2 and result['data']['has_more']
    assert result['data_kind'] == 'simulated_bank' and result['amount_unit'] == 'fen'
    detail = await nova.execute_tool(call('get_card'), context(db, 'cards', cards=CardContext(selected_card_id='C1')))
    page = (await card_service.list_cards(db, user_id='U1'))[0]
    for key in ('status', 'account_id', 'single_txn_limit_fen', 'daily_txn_limit_fen', 'state_version'):
        assert detail['data'][key] == page[key]
    assert detail['data']['card_number'] == '****0001'
    assert '62220000' not in json.dumps(detail) and 'user_id' not in json.dumps(detail)
    result = await nova.execute_tool(call('list_cards', {'status': 'LOCKED', 'card_type': 'CREDIT', 'last_four': '0002'}), context(db))
    assert result['data']['total'] == 1 and result['data']['items'][0]['credit_limit_fen'] == 2000000
    assert (await nova.execute_tool(call('list_cards', {'is_virtual': True}), context(db)))['data']['total'] == 0


@pytest.mark.asyncio
async def test_card_ordinals_skip_lost_cards_by_default(db):
    (await db.get(CardORM, 'C1')).status = 'LOST'
    await db.commit()
    data = (await nova.execute_tool(call('list_cards'), context(db)))['data']
    cards = {row['card_id']: row for row in data['items']}
    assert cards['C1']['lost_card_ordinal'] == 1
    assert 'card_ordinal' not in cards['C1']
    assert cards['C2']['card_ordinal'] == 1
    assert 'lost_card_ordinal' not in cards['C2']
    assert '未挂失卡' in data['ordinal_rule']


@pytest.mark.asyncio
async def test_subscriptions_equal_page_summary_all_pages_and_not_charges(db):
    await seed_subscriptions(db)
    result = await nova.execute_tool(call('list_subscriptions', {'page_size': 1}), context(db))
    assert result['data']['total'] == 3 and len(result['data']['items']) == 1
    assert result['data']['summary']['monthly_commitment_fen'] == 4000
    assert result['data']['summary']['active_count'] == 2
    assert result['data']['summary']['cancelled_count'] == 1
    detail = await nova.execute_tool(call('get_subscription'), context(db, 'subscriptions', subscriptions=SubscriptionContext(selected_subscription_id='S1')))
    page = (await subscription_service.list_subscriptions(user_id='U1', session=db))[0]
    for key in ('merchant_name', 'amount_fen', 'status', 'billing_cycle', 'state_version'):
        assert detail['data'][key] == page[key]
    assert detail['data']['debit_account_label'] == '****0001' and 'amount' not in detail['data']
    cancelled = await nova.execute_tool(call('list_subscriptions', {'status': 'CANCELLED'}), context(db))
    assert cancelled['data']['summary']['monthly_commitment_fen'] == 0
    assert cancelled['data']['items'][0]['cancelled_at'].endswith('Z')
    filtered = await nova.execute_tool(call('list_subscriptions', {'keyword': '云盘'}), context(db))
    assert filtered['data']['total'] == 1 and filtered['data']['summary']['monthly_commitment_fen'] == 1500


@pytest.mark.asyncio
async def test_summary_excludes_non_monthly_and_non_cny(db):
    await seed_subscriptions(db)
    (await db.get(SubscriptionORM, 'S1')).currency = 'USD'
    (await db.get(SubscriptionORM, 'S4')).billing_cycle = 'YEARLY'
    await db.commit()
    data = (await nova.execute_tool(call('list_subscriptions'), context(db)))['data']
    assert data['summary']['monthly_commitment_fen'] == 0 and data['summary']['active_count'] == 2


@pytest.mark.asyncio
async def test_ownership_explicit_and_forged_page_selection(db):
    await seed_subscriptions(db)
    for name, key, foreign, page, field in [('get_card', 'card_id', 'C3', 'cards', {'cards': CardContext(selected_card_id='C3')}),
        ('get_subscription', 'subscription_id', 'S3', 'subscriptions', {'subscriptions': SubscriptionContext(selected_subscription_id='S3')})]:
        code = 'CARD_NOT_FOUND' if name == 'get_card' else 'SUBSCRIPTION_NOT_FOUND'
        for id in (foreign, 'missing'):
            assert (await nova.execute_tool(call(name, {key: id}), context(db)))['error'] == code
        assert (await nova.execute_tool(call(name), context(db, page, **field)))['error'] == code
        assert (await nova.execute_tool(call(name), context(db)))['error'] == 'MISSING_SELECTION'
    # 即使构造了属于本人、关联他人账户的脏数据，也不返回跨账户事实。
    (await db.get(CardORM, 'C1')).account_id = 'A3'
    (await db.get(SubscriptionORM, 'S1')).debit_account_id = 'A3'
    await db.commit()
    assert (await nova.execute_tool(call('get_card', {'card_id': 'C1'}), context(db)))['error'] == 'CARD_NOT_FOUND'
    assert (await nova.execute_tool(call('get_subscription', {'subscription_id': 'S1'}), context(db)))['error'] == 'SUBSCRIPTION_NOT_FOUND'


@pytest.mark.asyncio
async def test_strict_arguments_and_no_write_tools(db):
    for name in ('list_cards', 'get_card', 'list_subscriptions', 'get_subscription'):
        assert (await nova.execute_tool(call(name)))['error'] == 'AUTH_CONTEXT_REQUIRED'
        for arguments in ({'user_id': 'U2'}, {'state_version': 1}, {'confirmation_token': 'secret'}):
            assert (await nova.execute_tool(call(name, arguments), context(db)))['error'] == 'INVALID_ARGUMENTS'
    for name, arguments in [('list_cards', {'page_size': 51}), ('list_cards', {'is_virtual': 'true'}),
        ('list_cards', {'last_four': '1'}), ('list_subscriptions', {'keyword': ' '}),
        ('list_subscriptions', {'status': 'bad'}), ('get_subscription', {'subscription_id': 'a' * 41})]:
        assert (await nova.execute_tool(call(name, arguments), context(db)))['error'] == 'INVALID_ARGUMENTS'
    for name in ('cancel_subscription', 'simulate_subscription_charge', 'card_unlock', 'card_report_lost',
                 'confirm_card_operation', 'verify_card_operation', 'simulate_card_purchase'):
        assert (await nova.execute_tool(call(name), context(db)))['error'] == 'UNKNOWN_TOOL'


@pytest.mark.parametrize('page, fields', [('home', {'cards': {'selected_card_id': 'C1'}}),
    ('cards', {'subscriptions': {'selected_subscription_id': 'S1'}}),
    ('subscriptions', {'subscriptions': {'amount_fen': 1}})])
def test_context_rejects_wrong_page_and_client_facts(page, fields):
    with pytest.raises(ValidationError):
        PageContext(page=page, **fields)


@pytest.mark.asyncio
async def test_nova_http_context_and_auth(client):
    body = {'message': '这张卡的状态和限额是多少？', 'page_context': {'version': 1, 'page': 'cards', 'cards': {'selected_card_id': 'C2'}}}
    assert (await client.post('/api/v1/nova/chat', json=body)).status_code == 401
    response = await client.post('/api/v1/nova/chat', headers=headers(), json=body)
    assert response.status_code == 200
    assert response.json()['tool_calls'] == []
    assert response.json()['mode'] == 'offline'
    body['page_context']['cards']['selected_card_id'] = 'C3'
    response = await client.post('/api/v1/nova/chat', headers=headers(), json=body)
    assert response.json()['tool_calls'] == []
    body['page_context']['user_id'] = 'U2'
    assert (await client.post('/api/v1/nova/chat', headers=headers(), json=body)).status_code == 422


async def card_session(db, page='home', **fields):
    from backend.app.services.bank import nova_conversations
    session_id = (await nova_conversations.create(db, 'U1'))['session_id']
    return replace(context(db, page, **fields), session_id=session_id, request_id='REQ-card-1')


def card_call(tool_action, task_id=None, submit=False, clear=None, card_type='card_operation', **fields):
    arguments = {'action': tool_action, 'card_type': card_type}
    if task_id is not None:
        arguments['card_id'] = task_id
    changes = {}
    if fields:
        changes['set'] = fields
    if clear:
        changes['clear'] = clear
    if submit:
        changes['submit'] = True
    if changes:
        arguments[card_type] = changes
    return call('manage_task_card', arguments)


def card_url(ctx, card_id, suffix, card_type='card_operation'):
    return f"/api/v1/nova/task-sessions/{ctx.session_id}/cards/{card_type}/{card_id}/{suffix}"


async def confirm(client, operation_id):
    view = (await client.get(f"/api/v1/cards/operations/{operation_id}", headers=headers())).json()
    return await client.post(f"/api/v1/cards/operations/{operation_id}/confirm", headers=headers(),
                             json={'digest': view['digest']})


@pytest.mark.asyncio
async def test_agent_generates_confirmation_that_only_the_user_confirms(client, db):
    from backend.app.services.ai.grounding import evidence_for
    from backend.app.services.ai.nova_session_view import get_session
    ctx = await card_session(db, 'cards', cards=CardContext(selected_card_id='C1'))
    result = await nova.execute_tool(card_call('create', status_action='card_lock', submit=True), ctx)
    card = result['card']
    assert card['card_type'] == 'card_operation' and card['fields']['card_id'] == 'C1'
    assert card['status'] == 'AWAITING_CONFIRMATION' and card['fields']['tab'] == 'card_lock'
    operation = card['operation']
    assert operation['operation_id'].startswith('NOVA-') and operation['permission_level'] == 'yellow'
    assert '尚未执行' in result['reply'] and 'digest' not in json.dumps(card)
    assert '尚未执行' in evidence_for(0, {'name': 'manage_task_card', 'result': result}).text
    assert (await db.get(CardORM, 'C1', populate_existing=True)).status == 'ACTIVE'

    # 只有本人能在卡片授权接口确认；他人看不到。
    assert (await client.get(f"/api/v1/cards/operations/{operation['operation_id']}", headers=headers('U2'))).status_code == 404
    done = await confirm(client, operation['operation_id'])
    assert done.json()['status'] == 'COMPLETED'
    assert (await db.get(CardORM, 'C1', populate_existing=True)).status == 'LOCKED'
    task = (await get_session(db, 'U1', ctx.session_id))['card_operations'][0]
    assert task['card']['status'] == 'COMPLETED' and task['operation']['allowed_actions'] == []


@pytest.mark.asyncio
async def test_comprehensive_card_submits_all_pending_changes_with_the_strictest_verification(client, db):
    ctx = await card_session(db)
    opened = await nova.execute_tool(card_call('create', card_id='C1', daily_txn_limit='30000', overseas_enabled=True,
                                               status_action='card_lock'), ctx)
    card = opened['card']
    assert card['pending_changes'] == ['锁定卡片', '单日限额 50,000.00 元 → 30,000.00 元', '开启境外交易']
    assert {item['option_id'] for item in card['options']['tabs'] if item['pending']} == {
        'card_lock', 'card_set_transaction_limits', 'card_set_channels'}
    assert card['fields']['single_txn_limit'] == '10000.00' and card['blocking'] is None
    submitted = await nova.execute_tool(card_call('update', card['card_id'], submit=True), replace(ctx, request_id='REQ-card-2'))
    operation = submitted['card']['operation']
    # 调低限额只需确认，但打开境外交易需要验证码：整份按最高的一项要求验证码。
    assert operation['action'] == 'card_batch_update' and operation['permission_level'] == 'red'
    assert operation['batch_actions'] == ['card_set_transaction_limits', 'card_set_channels', 'card_lock']
    assert [change['field'] for change in operation['changes']] == ['single_txn_limit_fen', 'daily_txn_limit_fen',
                                                                   'overseas_enabled', 'status']
    assert '验证码' in submitted['reply']
    assert (await confirm(client, operation['operation_id'])).json()['status'] == 'AWAITING_MFA'
    assert await db.scalar(select(func.count()).select_from(CardOperationORM)) == 1


@pytest.mark.asyncio
async def test_virtual_card_task_applies_with_a_debit_account(db):
    ctx = await card_session(db)
    result = await nova.execute_tool(card_call('create', card_type='card_virtual', account_id='A1', submit=True), ctx)
    card = result['card']
    assert card['card_type'] == 'card_virtual' and card['fields']['account_id'] == 'A1'
    assert card['operation']['permission_level'] == 'yellow'
    assert card['operation']['changes'][0]['after'] == '****0001'
    assert await db.scalar(select(func.count()).select_from(CardORM).where(CardORM.is_virtual.is_(True))) == 0


@pytest.mark.asyncio
async def test_select_card_carries_the_intent_and_hands_over_to_the_comprehensive_card(client, db):
    from backend.app.services.ai import task_graph_status
    ctx = await card_session(db)
    # 只有 C1 能改限额（C2 已锁定）：不打开选卡卡，直接为 C1 打开综合卡并带上单笔限额。
    single = await nova.execute_tool(card_call('create', card_type='card_select', single_txn_limit='4000'), ctx)
    assert single['card']['card_type'] == 'card_operation' and single['card']['fields']['card_id'] == 'C1'
    assert single['card']['fields']['single_txn_limit'] == '4000' and '已直接选定' in single['reply']

    # 已有未完成的 C1 综合卡；本人明确说是另一张卡时才打开选卡卡。
    lost = await nova.execute_tool(card_call('create', card_type='card_select', status_action='card_report_lost',
                                             other_card=True), replace(ctx, request_id='REQ-card-2'))
    router = lost['card']
    assert router['card_type'] == 'card_select' and router['fields']['intent_summary'] == '卡片挂失'
    assert {item['option_id'] for item in router['options']['cards']} == {'C1', 'C2'}
    assert router['missing_fields'] == ['要办理的银行卡'] and '要办理：卡片挂失' in lost['reply']
    states = await task_graph_status.card_states(replace(ctx, request_id='REQ-card-3'))
    assert states[router['card_id']]['state'] == 'waiting_user'

    picked = await client.post(card_url(ctx, router['card_id'], 'changes', 'card_select'), headers=headers(), json={
        'request_id': 'REQ-user-pick', 'card_version': router['version'], 'changes': {'set': {'card_id': 'C2'}}})
    assert picked.status_code == 200, picked.text
    card = picked.json()['card']
    assert card['card_type'] == 'card_operation' and card['fields']['card_id'] == 'C2'
    assert card['fields']['status_action'] == 'card_report_lost' and card['pending_changes'] == ['卡片挂失']
    assert picked.json()['switched_from'] == router['card_id']
    assert sorted(item['kind'] for item in picked.json()['card_operations']) == ['card', 'card']
    # 选卡卡结束视为完成，等待选卡的任务图节点随之完成、后续步骤继续执行。
    states = await task_graph_status.card_states(replace(ctx, request_id='REQ-card-4'))
    assert states[router['card_id']]['state'] == 'done' and states[card['card_id']]['state'] == 'waiting_user'


@pytest.mark.asyncio
async def test_comprehensive_card_degrades_invalid_fields_and_reports_conflicts(db):
    ctx = await card_session(db)
    unknown = await nova.execute_tool(card_call('create', status_action='card_report_lost'), ctx)
    assert unknown['card']['card_type'] == 'card_select'
    foreign = await nova.execute_tool(card_call('create', card_id='C3', status_action='card_report_lost'),
                                      replace(ctx, request_id='REQ-card-2'))
    assert foreign['card']['card_type'] == 'card_select' and foreign['rejected'] == ['目标卡片']
    locked = await nova.execute_tool(card_call('create', card_id='C2', status_action='card_lock', submit=True),
                                     replace(ctx, request_id='REQ-card-3'))
    assert locked['rejected'] == ['状态操作'] and 'submit_error' not in locked
    assert locked['card']['fields']['status_action'] is None
    for arguments in ({'card_id': 'C2', 'credit_limit': '1.001'}, {'card_id': 'C1', 'tab': 'card_delete'}):
        bad = await nova.execute_tool(card_call('create', **arguments), replace(ctx, request_id='REQ-card-4'))
        assert bad['error'] == 'INVALID_ARGUMENTS'
    over = await nova.execute_tool(card_call('create', card_id='C1', single_txn_limit='80000', submit=True),
                                   replace(ctx, request_id='REQ-card-5'))
    assert over['submit_error'] and over['card']['notice'] == over['submit_error']['message']
    assert over['card']['fields']['single_txn_limit'] == '80000' and over['card']['status'] == 'DRAFT'
    conflict = await nova.execute_tool(card_call('update', over['card']['card_id'], status_action='card_report_lost',
                                                 single_txn_limit='8000', submit=True), replace(ctx, request_id='REQ-card-6'))
    assert conflict['submit_error']['code'] == 'CARD_TASK_CONFLICT' and '只能单独办理' in conflict['card']['blocking']
    assert await db.scalar(select(func.count()).select_from(CardOperationORM)) == 0


@pytest.mark.asyncio
async def test_user_and_agent_edit_the_same_card_task(client, db):
    """本人在卡上的修改与模型写入同一张卡；修改会撤销未确认的确认信息。"""
    from backend.app.services.ai.nova_session_view import get_session
    (await db.get(CardORM, 'C2')).status = 'ACTIVE'
    await db.commit()
    ctx = await card_session(db)
    opened = await nova.execute_tool(card_call('create', card_id='C2', tab='card_adjust_credit_limit'), ctx)
    card = opened['card']
    assert card['fields']['credit_limit'] == '20000.00' and card['missing_fields'] == ['要办理的修改']
    entry_id = card['card_id']

    edited = await client.post(card_url(ctx, entry_id, 'changes'), headers=headers(), json={
        'request_id': 'REQ-user-edit-1', 'card_version': card['version'],
        'changes': {'set': {'credit_limit': '15000'}, 'submit': True}})
    assert edited.status_code == 200, edited.text
    first = edited.json()['card']
    assert first['status'] == 'AWAITING_CONFIRMATION' and first['fields']['credit_limit'] == '15000'
    first_op = first['operation']['operation_id']
    stale = await client.post(card_url(ctx, entry_id, 'changes'), headers=headers(), json={
        'request_id': 'REQ-user-edit-2', 'card_version': card['version'], 'changes': {'set': {'credit_limit': '1'}}})
    assert stale.status_code == 409
    foreign = await client.post(card_url(ctx, entry_id, 'changes'), headers=headers('U2'), json={
        'request_id': 'REQ-user-edit-3', 'card_version': first['version'], 'changes': {'set': {'credit_limit': '1'}}})
    assert foreign.status_code == 404
    fixed = await client.post(card_url(ctx, entry_id, 'changes'), headers=headers(), json={
        'request_id': 'REQ-user-edit-4', 'card_version': first['version'], 'changes': {'set': {'card_id': 'C1'}}})
    assert fixed.status_code == 422

    # 模型读到本人刚改的值，再改额度：旧确认单被撤销，从未执行。
    read = await nova.execute_tool(call('manage_task_card', {'action': 'read', 'card_type': 'card_operation',
                                                             'card_id': entry_id}), ctx)
    assert read['card']['fields']['credit_limit'] == '15000'
    agent = await nova.execute_tool(card_call('update', entry_id, credit_limit='12000'), replace(ctx, request_id='REQ-card-2'))
    assert agent['changed'] == ['信用额度'] and agent['card']['status'] == 'DRAFT'
    assert (await db.get(CardOperationORM, first_op, populate_existing=True)).status == 'CANCELLED'
    task = (await get_session(db, 'U1', ctx.session_id))['card_operations'][0]
    assert task['card']['fields']['credit_limit'] == '12000'
    assert (await db.get(CardORM, 'C2', populate_existing=True)).credit_limit_fen == 2000000

    closed = await client.post(card_url(ctx, entry_id, 'cancel'), headers=headers(), json={
        'request_id': 'REQ-user-close', 'card_version': agent['card']['version']})
    assert closed.status_code == 200 and closed.json()['card_operations'] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('via', ['ui', 'agent'])
async def test_card_task_can_be_cancelled_after_confirmation_while_mfa_is_pending(client, db, via):
    from backend.app.services.ai.nova_session_view import get_session
    ctx = await card_session(db)
    opened = await nova.execute_tool(card_call('create', card_id='C1', status_action='card_report_lost', submit=True), ctx)
    operation = opened['card']['operation']
    assert (await confirm(client, operation['operation_id'])).json()['status'] == 'AWAITING_MFA'
    entry_id = opened['card']['card_id']
    task = (await get_session(db, 'U1', ctx.session_id))['card_operations'][0]
    assert task['card']['status'] == 'AWAITING_MFA' and not task['card']['editable']
    blocked = await nova.execute_tool(card_call('update', entry_id, status_action='card_lock'), replace(ctx, request_id='REQ-card-2'))
    assert blocked['error'] == 'TASK_NOT_EDITABLE'
    if via == 'ui':
        dismissed = await client.post(card_url(ctx, entry_id, 'cancel'), headers=headers(), json={
            'request_id': 'REQ-cancel-mfa', 'card_version': task['card']['version']})
        assert dismissed.status_code == 200 and dismissed.json()['card_operations'] == []
    else:
        cancelled = await nova.execute_tool(card_call('cancel', entry_id), replace(ctx, request_id='REQ-card-3'))
        assert cancelled['card']['status'] == 'CANCELLED' and '没有改变' in cancelled['reply']
    assert (await db.get(CardOperationORM, operation['operation_id'], populate_existing=True)).status == 'CANCELLED'
    assert (await get_session(db, 'U1', ctx.session_id))['card_operations'] == []
    assert (await db.get(CardORM, 'C1', populate_existing=True)).status == 'ACTIVE'


def test_agent_has_card_skill_but_no_authorization_tools():
    skill = load_skill('card')
    assert 'card' in {skill for skill, *_ in nova_runtime.SKILL_CONTEXTS}
    assert all(name in skill for name in ('card_virtual', 'card_select', 'card_operation'))
    assert 'list_card_transactions' in nova.TOOL_REGISTRY and 'preview_card_operation' not in nova.TOOL_REGISTRY
    assert not [name for name in nova.TOOL_REGISTRY if name != 'verify_outgoing_transfer' and any(word in name for word in ('confirm', 'verify', 'authorize'))]
    # Transfer verification reads posted ledger/status facts and grants no authority.


def test_card_task_schema_explains_fields():
    from backend.app.services.ai.task_cards.card_operation import CardOperationValues
    fields = CardOperationValues.model_json_schema()['properties']
    assert all(fields[name].get('description') for name in (
        'tab', 'status_action', 'card_id', 'credit_limit', 'single_txn_limit', 'daily_txn_limit',
        'online_enabled', 'atm_enabled', 'overseas_enabled', 'contactless_enabled'))
    description = nova.TOOL_REGISTRY['manage_task_card']['schema']['function']['description']
    assert all(name in description for name in ('card_virtual', 'card_select', 'card_operation'))
    assert '验证码只能本人' in description


@pytest.mark.asyncio
async def test_card_transactions_tool_explains_declines(db):
    await card_service.simulate_card_purchase(db, user_id='U1', card_id='C2', operation_id='PURCHASE-LOCKED',
                                              amount_fen=1000, merchant='便利店', channel='pos')
    await db.commit()
    ctx = context(db, 'cards', cards=CardContext(selected_card_id='C2'))
    result = await nova.execute_tool(call('list_card_transactions'), ctx)
    data = result['data']
    assert result['source'] == 'cards.authorizations' and data['total'] == 1
    assert data['items'][0]['approved'] is False and data['items'][0]['message']
    assert data['card_number'].startswith('****') and 'user_id' not in json.dumps(result)
    declined = await nova.execute_tool(call('list_card_transactions', {'approved': True}), ctx)
    assert declined['data']['total'] == 0
    from backend.app.services.ai.grounding import evidence_for
    assert '被拒绝' in evidence_for(0, {'name': 'list_card_transactions', 'result': result}).text
    foreign = await nova.execute_tool(call('list_card_transactions', {'card_id': 'C3'}), context(db))
    assert foreign['error'] == 'CARD_NOT_FOUND'


def subscription_call(action, card_id=None, **fields):
    arguments = {'action': action, 'card_type': 'subscription'}
    if card_id is not None:
        arguments['card_id'] = card_id
    if fields:
        arguments['subscription'] = {'set': fields}
    return call('manage_task_card', arguments)


@pytest.mark.asyncio
async def test_subscription_cancellation_is_a_chat_task_the_agent_cannot_confirm(client, db):
    from backend.app.services.ai.nova_session_view import get_session
    from backend.app.services.ai.grounding import evidence_for
    from backend.app.services.bank import nova_conversations
    await seed_subscriptions(db)
    session_id = (await nova_conversations.create(db, 'U1'))['session_id']
    ctx = replace(context(db, 'subscriptions', subscriptions=SubscriptionContext(selected_subscription_id='S1')),
                  session_id=session_id, request_id='REQ-sub-1')
    # "这个订阅"沿用页面选中项。
    result = await nova.execute_tool(subscription_call('create'), ctx)
    card = result['card']
    assert card['fields']['subscription_id'] == 'S1' and card['subscription']['merchant_name'] == '音乐会员'
    assert card['status'] == 'DRAFT' and card['awaiting_user']
    assert 'token' not in json.dumps(result) and '尚未取消' in result['reply']
    assert '尚未取消' in evidence_for(0, {'name': 'manage_task_card', 'result': result}).text
    assert (await db.get(SubscriptionORM, 'S1', populate_existing=True)).status == 'ACTIVE'
    task = (await get_session(db, 'U1', session_id))['subscription_tasks'][0]
    assert task['subscription']['subscription_id'] == 'S1' and task['origin_request_id'] == 'REQ-sub-1'

    # 已取消或他人的订阅只丢弃这一项，卡片仍打开供本人选择。
    plain = replace(context(db), session_id=session_id)
    inactive = await nova.execute_tool(subscription_call('create', subscription_id='S2'), replace(plain, request_id='REQ-sub-2'))
    assert inactive['rejected'] == ['订阅'] and inactive['card']['fields']['subscription_id'] is None
    assert {item['option_id'] for item in inactive['card']['options']['subscriptions']} == {'S1', 'S4'}
    entry_id = inactive['card']['card_id']

    # 本人在卡上选择：与模型写入同一张卡，不合格的值直接拒绝。
    base = f"/api/v1/nova/task-sessions/{session_id}/cards/subscription/{entry_id}"
    version = inactive['card']['version']
    for key, code in (('S3', 422), ('S2', 422)):
        response = await client.post(base + '/changes', headers=headers(),
                                     json={'request_id': f'REQ-pick-{key}', 'card_version': version,
                                           'changes': {'set': {'subscription_id': key}}})
        assert response.status_code == code
    chosen = await client.post(base + '/changes', headers=headers(), json={
        'request_id': 'REQ-pick-S4', 'card_version': version, 'changes': {'set': {'subscription_id': 'S4'}}})
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()['card']['subscription']['merchant_name'] == '云盘会员'
    stale = await client.post(base + '/cancel', headers=headers(), json={'request_id': 'REQ-stale-close', 'card_version': version})
    assert stale.status_code == 409
    version = chosen.json()['card']['version']
    assert (await client.post(base + '/cancel', headers=headers('U2'),
                              json={'request_id': 'REQ-foreign-close', 'card_version': version})).status_code == 404
    closed = await client.post(base + '/cancel', headers=headers(), json={'request_id': 'REQ-close', 'card_version': version})
    assert [item['subscription_id'] for item in closed.json()['subscription_tasks']] == ['S1']
    assert (await db.get(SubscriptionORM, 'S4', populate_existing=True)).status == 'ACTIVE'
    assert 'subscription' in {skill for skill, *_ in nova_runtime.SKILL_CONTEXTS}


@pytest.mark.asyncio
async def test_subscription_card_opens_by_name_and_agent_closes_it(db):
    from backend.app.services.ai.nova_session_view import get_session
    from backend.app.services.ai.nova_runtime import inspect_active_tasks, llm_finish_tool
    from backend.app.services.bank import nova_conversations
    await seed_subscriptions(db)
    session_id = (await nova_conversations.create(db, 'U1'))['session_id']
    ctx = replace(context(db), session_id=session_id, request_id='REQ-manage-sub')
    opened = await nova.execute_tool(subscription_call('create', merchant_name='云盘会员'), ctx)
    assert opened['card']['fields']['subscription_id'] == 'S4'
    repeated = await nova.execute_tool(subscription_call('create', merchant_name='云盘会员'),
                                       replace(ctx, request_id='REQ-manage-sub-repeat'))
    assert repeated['card']['card_id'] == opened['card']['card_id']
    assert repeated['error'] == 'SUBSCRIPTION_CARD_NO_CHANGE'
    tasks = (await get_session(db, 'U1', session_id))['subscription_tasks']
    assert len(tasks) == 1 and tasks[0]['subscription']['merchant_name'] == '云盘会员'
    active = await inspect_active_tasks(ctx)
    assert active['unfinished_execute_tasks'][0]['type'] == 'subscription'
    finish = await llm_finish_tool(ctx, [{'name': 'manage_task_card', 'result': opened}])
    assert finish['target_execute_task_ids'] == [tasks[0]['entry_id']]

    cancelled = await nova.execute_tool(subscription_call('cancel', opened['card']['card_id']), ctx)
    assert cancelled['card']['status'] == 'CANCELLED' and '订阅本身没有被取消' in cancelled['reply']
    assert (await get_session(db, 'U1', session_id))['subscription_tasks'] == []
    assert (await db.get(SubscriptionORM, 'S4', populate_existing=True)).status == 'ACTIVE'
    assert (await inspect_active_tasks(ctx))['unfinished_execute_tasks'] == []
    closed = await llm_finish_tool(ctx, [{'name': 'manage_task_card', 'result': cancelled}])
    assert closed['target_execute_task_ids'] == [] and closed['outcome'] == 'completed'


@pytest.mark.asyncio
async def test_subscription_card_duplicate_names_then_agent_picks(db):
    from backend.app.services.ai.nova_session_view import get_session
    from backend.app.services.bank import nova_conversations
    await seed_subscriptions(db)
    (await db.get(SubscriptionORM, 'S4')).merchant_name = '音乐会员'
    await db.commit()
    session_id = (await nova_conversations.create(db, 'U1'))['session_id']
    ctx = replace(context(db), session_id=session_id, request_id='REQ-duplicate-sub')
    picker = await nova.execute_tool(subscription_call('create', merchant_name='音乐会员'), ctx)
    card = picker['card']
    assert card['fields']['subscription_id'] is None and card['fields']['merchant_name'] == '音乐会员'
    assert {item['option_id'] for item in card['options']['subscriptions']} == {'S1', 'S4'}
    assert '多项' in picker['reply']
    pending = (await get_session(db, 'U1', session_id))['subscription_tasks'][0]
    assert pending['subscription'] is None and pending['merchant_name_hint'] == '音乐会员'

    mismatch = await nova.execute_tool(subscription_call('update', card['card_id'], merchant_name='音乐会员',
                                                         subscription_id='S3'), replace(ctx, request_id='REQ-d2'))
    assert mismatch['error'] == 'SUBSCRIPTION_CARD_NO_CHANGE' and mismatch['rejected'] == ['订阅']
    unknown = await nova.execute_tool(subscription_call('update', card['card_id'], merchant_name='不存在的订阅'),
                                      replace(ctx, request_id='REQ-d3'))
    assert unknown['rejected'] == ['订阅名称']

    # 用户说明是第二项后，模型在同一张卡上选定。
    picked = await nova.execute_tool(subscription_call('update', card['card_id'], subscription_id='S4'),
                                     replace(ctx, request_id='REQ-d4'))
    assert picked['changed'] == ['订阅'] and picked['card']['subscription']['subscription_id'] == 'S4'
    assert (await nova.execute_tool(subscription_call('cancel', card['card_id']),
                                    replace(ctx, user_id='U2', request_id='REQ-d5')))['error'] == 'SESSION_NOT_FOUND'




@pytest.mark.asyncio
async def test_operation_without_a_named_card_continues_the_open_comprehensive_card(db):
    ctx = await card_session(db)
    opened = await nova.execute_tool(card_call('create', card_id='C1', overseas_enabled=True), ctx)
    entry_id = opened['card']['card_id']
    # “我要挂失”没指明卡：两张卡都能挂失，但本对话有未完成的 C1 综合卡，默认继续修改它。
    lost = await nova.execute_tool(card_call('create', card_type='card_select', status_action='card_report_lost'),
                                   replace(ctx, request_id='REQ-card-2'))
    card = lost['card']
    assert card['card_type'] == 'card_operation' and card['card_id'] == entry_id
    assert card['fields']['status_action'] == 'card_report_lost' and card['fields']['overseas_enabled'] is True
    assert '沿用未完成' in lost['reply']
    # 本人明确说是另一张卡时才打开选卡卡。
    other = await nova.execute_tool(card_call('create', card_type='card_select', status_action='card_report_lost',
                                              other_card=True), replace(ctx, request_id='REQ-card-3'))
    assert other['card']['card_type'] == 'card_select'
    assert {item['option_id'] for item in other['card']['options']['cards']} == {'C1', 'C2'}
