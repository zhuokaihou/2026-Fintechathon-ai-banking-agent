import json

from backend.app.services.ai import nova_tools
from backend.app.services.bank import nova_bill_results


def budget_result(month='2026-11'):
    return nova_tools.envelope('bills.budgets', {
        'month': month, 'as_of': '2026-11-27T09:38:05+08:00', 'notices': [],
        'items': [{'budget_id': 'B-1', 'month': month, 'account_id': None, 'category': 'dining',
                   'amount_fen': 200000, 'warning_percent': 80, 'active': True, 'version': 1,
                   'spent_fen': 216000, 'raw_net_spending_fen': 216000, 'remaining_fen': -16000,
                   'usage_percent': 108.0, 'projected_spending_fen': 233778,
                   'projection_has_variable_baseline': True, 'status': 'exceeded'}]},
        '2026-11-27T01:38:05Z')


def call(name, arguments, result):
    return {'name': name, 'arguments': json.dumps(arguments, ensure_ascii=False), 'result': result}


def test_only_results_the_model_chose_to_show_become_cards():
    reply = {'tool_calls': [
        call('get_budget_status', {'month': '2026-10'}, budget_result('2026-10')),
        call('get_budget_status', {'month': '2026-11', 'display': True}, budget_result()),
        call('list_transactions', {'date': '2026-11', 'display': True}, {'error': 'IGNORED'}),
    ]}
    cards = nova_bill_results.build_cards(reply, 'r-1')
    assert [(card['kind'], card['position']) for card in cards] == [('budgets', 1)]
    assert cards[0]['rows'][0]['badge'] == '已超支' and cards[0]['rows'][0]['progress'] == 108.0


def test_failed_result_never_becomes_a_card_even_when_requested():
    reply = {'tool_calls': [call('get_budget_status', {'display': True}, {'error': 'BANK_UNAVAILABLE'})]}
    assert nova_bill_results.build_cards(reply, 'r-2') == []


def test_model_is_told_when_its_result_is_shown():
    shown = nova_tools.shown(nova_tools.BudgetArguments(display=True), budget_result())
    assert shown['presentation'] == nova_tools.DISPLAY_NOTE
    assert 'presentation' not in nova_tools.shown(nova_tools.BudgetArguments(), budget_result())
    assert 'presentation' not in nova_tools.shown(nova_tools.BudgetArguments(display=True), {'error': 'X'})


def test_display_is_not_forwarded_to_bank_queries():
    arguments = nova_tools.CashflowArguments(days=10, display=True)
    request = nova_tools.CashflowScenario.model_validate(
        {key: getattr(arguments, key) for key in nova_tools.CashflowScenario.model_fields})
    assert request.days == 10 and not hasattr(request, 'display')
