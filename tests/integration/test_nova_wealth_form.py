"""聊天理财卡的服务端表单：本人与模型改的是同一张卡，检索、换一批与生成方案由服务端执行并写回卡片。"""
import pytest

from backend.app.models.wealth import WealthConversationORM
from backend.app.services.ai import wealth_form
from backend.app.services.ai.task_cards import CardContext, user_change
from tests.integration.test_nova_wealth import conversation
from tests.integration.test_wealth_bank import store  # noqa: F401  (fixture)


def share(product_id, share_class=None):
    return {'product_id': product_id, 'product_version': 1, 'share_class': share_class, 'tradable': True,
            'status': 'on_sale', 'product_risk_level': 2, 'disclosure_version': 1}


def family(family_id, name, bucket, *shares, ):
    return {'family_id': family_id, 'name': name, 'bucket': bucket, 'share_classes': list(shares), 'evidence': {}}


BOND = family('FAM-1', '测试债基', None, share('F01A', 'A'), share('F01C', 'C'))
OTHER = family('FAM-2', '测试债基二号', None, share('F02A', 'A'))
NEXT = family('FAM-3', '测试债基三号', None, share('F03A', 'A'))


@pytest.fixture
def bank_actions(monkeypatch):
    calls = []

    async def fake(db, user_id, task_id, action, params, bank):
        calls.append((action, params))
        if action == 'recommend_products' and params.get('cursor'):
            return {'status': 'ok', 'data': {'bucket': None, 'filter': params['filter'], 'items': [NEXT], 'next_cursor': None}}
        if action == 'recommend_products':
            return {'status': 'ok', 'data': {'bucket': None, 'filter': params['filter'], 'items': [BOND, OTHER],
                                             'next_cursor': 'cursor-1'}}
        raise AssertionError(action)

    monkeypatch.setattr(wealth_form, 'run_action', fake)
    monkeypatch.setattr(wealth_form, '_handlers', lambda: ({'recommend_products': object()}, object()))
    return calls


def user(db):
    return CardContext(db=db, bank=None, user_id='U1', session_id='NOVA-test-session', request_id='REQ-user', actor='user')


async def card(db, task_id='NW-form', kind='recommend'):
    db.add(WealthConversationORM(session_id=task_id, user_id='U1', version=1, data={
        'nova_session_id': 'NOVA-test-session', 'request_id': 'r', 'context_id': 'test', 'closed': False,
        'command': {'kind': kind, 'products': [], 'category': None, 'name_query': None, 'cash_field': None, 'cash_yuan': None},
        'view_context': {'visible_products': [], 'selected_products': [], 'completed_stages': []}}))
    await db.commit()


async def change(db, version, changes, card_type='wealth_purchase', task_id='NW-form'):
    return await user_change(user(db), card_type, task_id, version, changes)


@pytest.mark.asyncio
async def test_user_and_server_fill_the_purchase_form(store, bank_actions):
    async with store() as db:
        await conversation(db)
        await card(db)
        # 只切换“匹配方式”也写进卡片，模型读卡时看到的是同一个值。
        result = await change(db, 1, {'search_mode': 'name'})
        assert result['card']['fields']['search_mode'] == 'name' and bank_actions == []
        version = result['card']['version']
        result = await change(db, version, {'category': 'bond_fund'})
        assert bank_actions[-1] == ('recommend_products', {'filter': {'mode': 'category', 'category': 'bond_fund'}})
        candidates = result['card']['options']['candidates']
        assert [(c['candidate_index'], c['label']) for c in candidates] == [(1, '测试债基'), (2, '测试债基二号')]
        assert candidates[0]['shares'] == [{'product_id': 'F01A', 'share_class': 'A'}, {'product_id': 'F01C', 'share_class': 'C'}]
        stored = next(item for item in result['wealth_cards'] if item['task_id'] == 'NW-form')
        assert stored['form']['candidate_groups'][0]['items'][0]['family_id'] == 'FAM-1'

        # 选 C 类并填金额，再换成 A 类：同一只基金只保留一种份额，金额随所选份额保留在卡上。
        result = await change(db, result['card']['version'], {'items': [{'product_id': 'F01C', 'amount_fen': 100000}]})
        assert [p['option_id'] for p in result['card']['fields']['selected_products']] == ['F01C']
        result = await change(db, result['card']['version'], {'items': [{'product_id': 'F01A'}]})
        assert [p['option_id'] for p in result['card']['fields']['selected_products']] == ['F01A']
        result = await change(db, result['card']['version'], {'items': [{'candidate_index': 2, 'amount_fen': 50000}]})
        selected = result['card']['fields']['selected_products']
        assert [(p['option_id'], p.get('amount_yuan')) for p in selected] == [('F01A', None), ('F02A', '500.00')]

        # 换一批由服务端执行；已选产品保留，模型读到的候选随之更新。
        searches = len(bank_actions)
        result = await change(db, result['card']['version'], {'advance': 'next_batch'})
        assert bank_actions[searches][1]['cursor'] == 'cursor-1'
        assert set(bank_actions[searches][1]['selected_family_ids']) == {'FAM-1', 'FAM-2'}
        labels = [c['label'] for c in result['card']['options']['candidates']]
        assert '测试债基三号' in labels
        assert [p['option_id'] for p in result['card']['fields']['selected_products']] == ['F01A', 'F02A']

        stale = None
        try:
            await change(db, 1, {'search_mode': 'category'})
        except Exception as error:
            stale = error
        assert getattr(stale, 'code', None) == 'STALE_CARD_VERSION'


@pytest.mark.asyncio
async def test_planning_form_generates_baseline_and_plan_on_the_server(store, monkeypatch):
    calls = []
    plan = {'portfolio_id': 'P1', 'buckets': [], 'advised_positions': [], 'cash_residual_fen': 0,
            'candidate_groups': [{'bucket': 'stable', 'filter': {'mode': 'general', 'bucket': 'stable'},
                                  'items': [family('FAM-1', '测试债基', 'stable', share('F01A', 'A'))], 'next_cursor': None}]}

    async def fake(db, user_id, task_id, action, params, bank):
        calls.append((action, params))
        return {'status': 'ok', 'data': plan if not params.get('selected') else {**plan, 'portfolio_id': 'P2'}}

    class Bank:
        async def assets(self, user_id):
            return {'cash': [{'account_type': 'savings', 'available_fen': 1_000_000}],
                    'asset_summary': {'positions_market_value_fen': 0}}

    monkeypatch.setattr(wealth_form, 'run_action', fake)
    monkeypatch.setattr(wealth_form, '_handlers', lambda: ({'plan_portfolio': object()}, object()))
    monkeypatch.setattr('backend.app.integrations.wealth_bank_api.HttpWealthBankApi', Bank)
    async with store() as db:
        await conversation(db)
        await card(db, 'NW-plan', 'planning')
        result = await change(db, 1, {'budget_field': 'reserve', 'budget_fen': 200000}, 'wealth_planning', 'NW-plan')
        assert calls == [('plan_portfolio', {})]
        assert result['card']['fields']['cash_yuan'] == '2000.00'
        assert [c['label'] for c in result['card']['options']['candidates']] == ['测试债基']
        result = await change(db, result['card']['version'], {'products': [{'candidate_index': 1}]}, 'wealth_planning', 'NW-plan')
        from backend.app.routers.nova import WealthViewContext, wealth_card_view
        steps = WealthViewContext(version=result['card']['version'], completed_stages=['match', 'selected'], selection_reviewed=True)
        await wealth_card_view('NOVA-test-session', 'NW-plan', steps, {'user_id': 'U1'}, db)
        result = await change(db, result['card']['version'], {'budget_field': 'reserve', 'budget_fen': 0, 'advance': 'next_step'}, 'wealth_planning', 'NW-plan')
        assert calls[-1] == ('plan_portfolio', {'selected': [{'product_id': 'F01A', 'product_version': 1, 'share_class': 'A'}],
                                                'cash_reserve_fen': 0, 'available_cash_fen': 1_000_000})
        stored = next(item for item in result['wealth_cards'] if item['task_id'] == 'NW-plan')
        assert stored['form']['portfolio']['portfolio_id'] == 'P2'
        assert 'budget' in stored['view_context']['completed_stages']
        assert stored['view_context']['selection_reviewed'] is True
        # 规划资金改了：原配置方案作废，规划资金之后的步骤重新进行。
        result = await change(db, result['card']['version'], {'budget_fen': 300000}, 'wealth_planning', 'NW-plan')
        stored = next(item for item in result['wealth_cards'] if item['task_id'] == 'NW-plan')
        assert 'portfolio' not in stored['form'] and 'budget' not in stored['view_context']['completed_stages']


def agent(db):
    return CardContext(db=db, bank=None, user_id='U1', session_id='NOVA-test-session', request_id='REQ-agent', actor='agent')


POSITIONS = {'table_data': {'rows': [
    {'position_key': 'P1', 'product_id': '000003', 'product_version': 1, 'product_name': '中海可转债债券A',
     'units': '1013.2084', 'redeemable_units': '1013.2084'},
    {'position_key': 'P2', 'product_id': '000004', 'product_version': 1, 'product_name': '中海可转债债券C',
     'units': '833.8828', 'redeemable_units': '833.8828'}]}}


@pytest.mark.asyncio
async def test_redemption_form_selects_and_fills_several_holdings_in_one_change(store, monkeypatch):
    async def fake(db, user_id, task_id, action, params, bank):
        assert action == 'list_positions'
        return {'status': 'ok', 'data': POSITIONS}
    monkeypatch.setattr(wealth_form, 'run_action', fake)
    async with store() as db:
        await conversation(db)
        await card(db, 'NW-redeem', 'redeem')
        await wealth_form.sync(db, 'U1', 'NW-redeem')
        # 模型一次勾选两只并都按持仓比例 100% 赎回。
        result = await user_change(agent(db), 'wealth_redemption', 'NW-redeem', None, {'holdings': [
            {'position_key': 'P1', 'input_mode': 'holding_ratio', 'value': '100'},
            {'position_key': 'P2', 'input_mode': 'holding_ratio', 'value': '100'}]})
        card_view = result['card']
        assert [c['position_key'] for c in card_view['options']['candidates']] == ['P1', 'P2']
        assert card_view['fields']['selected_holdings'] == ['P1', 'P2']
        assert {(i['position_key'], i['mode'], i['value']) for i in card_view['fields']['holding_inputs']} == {
            ('P1', 'holding_ratio', '100'), ('P2', 'holding_ratio', '100')}
        # 进入填写步骤后，只改数值不改勾选，不会触发回退。
        result = await user_change(user(db), 'wealth_redemption', 'NW-redeem', result['card']['version'], {'advance': 'next_step'})
        assert 'holdings' in result['card']['fields']['completed_stages']
        result = await user_change(agent(db), 'wealth_redemption', 'NW-redeem', None,
                                   {'holdings': [{'position_key': 'P1', 'input_mode': 'units', 'value': '500'}]})
        assert 'holdings' in result['card']['fields']['completed_stages'] and not result['card']['pending_backtrack']
        assert {i['position_key']: i['value'] for i in result['card']['fields']['holding_inputs']} == {'P1': '500', 'P2': '100'}
        result = await user_change(user(db), 'wealth_redemption', 'NW-redeem', result['card']['version'],
                                   {'holdings': [{'position_key': 'P1', 'input_mode': 'market_value', 'value': None}]})
        stored = next(item for item in result['wealth_cards'] if item['task_id'] == 'NW-redeem')
        inputs = stored['view_context']['redemption_inputs']
        # 卡上不再提供赎回方式，保存的输入一律为普通赎回。
        assert (inputs['P1']['mode'], inputs['P1']['value'], inputs['P1']['redemption']) == ('market_value', '', 'standard')
        assert inputs['P2']['value'] == '100'
        # 取消勾选：勾选步骤要重新完成，这只持仓的输入随之清除。
        result = await user_change(user(db), 'wealth_redemption', 'NW-redeem', result['card']['version'],
                                   {'holdings': [{'position_key': 'P2'}], 'selection': 'remove'})
        assert result['card']['fields']['selected_holdings'] == ['P1']
        assert 'holdings' not in result['card']['fields']['completed_stages']
        assert [i['position_key'] for i in result['card']['fields']['holding_inputs']] == ['P1']


@pytest.mark.asyncio
async def test_returns_period_and_detail_range_are_card_fields(store, monkeypatch):
    class Bank:
        async def call(self, method, path, body):
            return {'performance': {'start_date': '2026-10-20', 'end_date': '2026-11-19', 'amount_fen': 1013,
                                    'rate_percent': '0.10', 'period': body['period']}}
    monkeypatch.setattr('backend.app.integrations.wealth_bank_api.HttpWealthBankApi', Bank)
    async with store() as db:
        await conversation(db)
        await card(db, 'NW-returns', 'returns')
        result = await user_change(agent(db), 'wealth_returns', 'NW-returns', None, {'period': 'month'})
        assert result['card']['fields']['period'] == 'month'
        assert result['card']['fields']['returns']['amount_fen'] == 1013
        await card(db, 'NW-detail', 'detail')
        result = await user_change(user(db), 'wealth_view', 'NW-detail', 1, {'chart_period': '3m'})
        assert result['card']['fields']['chart_period'] == '3m'


def test_risk_card_shows_questions_and_answers_to_the_model():
    from backend.app.services.ai.task_cards.wealth import card_view
    card = card_view({'task_id': 'NW-risk', 'version': 1, 'closed': False, 'command': {'kind': 'assessment', 'products': []},
                      'view_context': {'risk_answers': {'payment': 2}, 'risk_adult': True}})
    questions = {q['id']: q for q in card['fields']['questions']}
    assert len(questions) == 9 and questions['payment']['answer'] == 2 and questions['income']['answer'] is None
    assert card['fields']['adult_declared_on_card'] is True


def test_planning_pools_refresh_by_exclusion_without_cursor():
    """规划卡的候选组没有分页游标，稳健、进取按排除已展示产品换批；活钱不换批；其他卡仍需游标。"""
    stable = {'bucket': 'stable', 'items': [BOND], 'next_cursor': None}
    cash = {'bucket': 'cash_management', 'items': [OTHER], 'next_cursor': None}
    assert wealth_form._refreshable('planning', stable)
    assert not wealth_form._refreshable('planning', cash)
    assert not wealth_form._refreshable('planning', {**stable, 'items': []})
    assert not wealth_form._refreshable('recommend', {'bucket': None, 'items': [BOND], 'next_cursor': None})
    assert wealth_form._refreshable('recommend', {'bucket': None, 'items': [BOND], 'next_cursor': 'cursor-1'})


def test_selected_products_stay_selected_off_the_candidate_list():
    """换批后已选产品不在候选里，仍从保存的资料中找到它，不需要塞回候选。"""
    picked = {**BOND, 'bucket': 'stable'}
    groups = [{'bucket': 'stable', 'items': [{**NEXT, 'bucket': 'stable'}]}]
    form = {'selected_families': [picked]}
    selected = wealth_form.enrich_selection(wealth_form._with_selected(groups, form), [{'product_id': 'F01A'}])
    assert selected[0]['family_id'] == 'FAM-1' and selected[0]['bucket'] == 'stable'
    assert wealth_form._selected_families(groups, form, selected) == [picked]
    assert [v['family_id'] for v in wealth_form.visible_products(groups, selected)] == ['FAM-3']
