"""Reply number grounding: replies are scripted model outputs, never rules applied to user input."""
import json
from types import SimpleNamespace

import pytest

from backend.app.services.ai import reply_numbers as rn
from backend.app.services.audit.context import execution

OVERVIEW = {'data': {'accounts': [
    {'account_id': 'A001', 'card_number_masked': '****8842', 'balance_fen': 4956700, 'held_fen': 460000,
     'available_fen': 4496700},
    {'account_id': 'A011', 'card_number_masked': '****8843', 'balance_fen': 1000000, 'held_fen': 0,
     'available_fen': 1000000}],
    'asset_summary': {'available_cash_fen': 5496700}}}
POSITIONS = {'positions': [
    {'product_name': '甲', 'cost': {'fen': 1044872}, 'market_value': {'fen': 1000777}},
    {'product_name': '乙', 'cost': {'fen': 571564}, 'market_value': {'fen': 568887}},
    {'product_name': '丙', 'cost': {'fen': 173319}, 'market_value': {'fen': 171785}}]}
LIMITS = {'items': [{'card_number': '****3301', 'single_txn_limit_fen': 600000, 'daily_txn_limit_fen': 5000000}]}


def pool(*results, user='查一下余额'):
    return rn.build_pool([{'role': 'user', 'content': user},
                          {'role': 'system', 'content': '工具返回资料：' + json.dumps(results[0], ensure_ascii=False)}],
                         list(results[1:]))


def kinds(text, source):
    return [problem.kind for problem in rn.check_text(text, source)]


def test_values_copied_from_tool_results_pass_in_yuan_or_fen():
    source = pool(OVERVIEW)
    assert kinds('可用余额合计 54,967.00 元，其中 ****8842 可用 ¥44,967.00。', source) == []
    assert kinds('可用 5,496,700 分，冻结 4,600 元。', source) == []


def test_miscopied_amount_is_flagged():
    source = pool(OVERVIEW)
    problems = rn.check_text('可用余额合计 5,496,800 分（约 54,968 元），足够转账。', source)
    assert [problem.raw for problem in problems] == ['5,496,800 分', '54,968 元']


def test_tenfold_unit_slip_is_flagged():
    source = pool(LIMITS)
    assert kinds('单笔限额 6,000 元、单日限额 50,000 元。', source) == []
    assert kinds('单笔限额 600 元、单日限额 5,000 元。', source) == ['money', 'money']


def test_rounding_to_the_written_precision_is_accepted():
    source = pool(OVERVIEW)
    assert kinds('可用资金约 5.5 万元。', source) == []
    assert kinds('可用资金约 5.7 万元。', source) == ['money']


def test_column_totals_partial_sums_and_two_amount_differences():
    source = pool(POSITIONS, OVERVIEW)
    assert kinds('3 只持仓成本合计 17,897.55 元，市值 17,414.49 元。', source) == []      # column totals
    assert kinds('甲和丙两只成本共 12,181.91 元。', source) == []                           # partial sum
    # A difference passes only when both amounts were stated in the reply first.
    assert kinds('A001 可用 44,967.00 元、A011 可用 10,000.00 元，A001 比 A011 多 34,967.00 元。', source) == []
    assert kinds('A001 比 A011 多 34,967.00 元。', source) == ['money']
    assert kinds('成本合计 17,620.32 元。', source) == ['money']


def test_shares_of_user_stated_amounts_but_not_tenfold():
    source = pool(OVERVIEW, user='聚餐120块让李四和王五AA，再给王五转5笔300')
    assert kinds('每人 40 元；5 笔合计 1,500 元。', source) == []
    assert kinds('合计 3,000 元。', source) == ['money']


def test_formula_with_grounded_operands_allows_derived_number():
    source = pool(OVERVIEW)
    assert kinds('三项相减 44,967.00 − 4,600.00 − 10,000.00 = 30,367.00 元，之后再提 30,367.00 元也可以。',
                 source) == []
    assert kinds('占比 44,967.00 ÷ 54,967.00 = 81.81%，之后再引用 81.81% 也可以。', source) == []
    assert kinds('三项相减 44,967.00 − 4,600.00 − 10,000.00 = 30,376.00 元。', source) == ['formula']
    assert kinds('剩余 12,345.00 − 4,600.00 = 7,745.00 元。', source) == ['formula']
    assert kinds('之后单独写 30,367.00 元。', source) == ['money']


def test_problems_name_the_category_and_number_without_judging_the_fix():
    """纠正提示说明哪一类、哪个数字没对上；不给出正确值，也不推断出错原因。"""
    source = pool(OVERVIEW)
    [wrong_result] = rn.check_text('三项相减 44,967.00 − 4,600.00 − 10,000.00 = 30,376.00 元。', source)
    assert (wrong_result.reason, wrong_result.subject) == ('formula_result', '30,376.00 元')
    [operand] = rn.check_text('剩余 12,345.00 − 4,600.00 = 7,745.00 元。', source)
    assert (operand.reason, operand.subject) == ('formula_operand', '12,345.00')
    [plain] = rn.check_text('可投资 31,259.00 元。', source)
    assert (plain.kind, plain.reason) == ('money', 'unmatched')

    text = rn.correction([wrong_result, operand, plain])
    assert '算式结果：' in text and '与等号后的 30,376.00 元 不一致' in text
    assert '算式中的数字：' in text and '12,345.00 未能与' in text
    assert '金额：' in text and '31,259.00 元 未能与' in text
    # 不替模型下结论：不写按所写数字算出的值，不猜单位错误，也不说“找不到依据”。
    assert '30,367' not in text and '单位' not in text and '找不到依据' not in text


def test_card_tails_must_come_from_context():
    source = pool(OVERVIEW)
    assert kinds('尾号 8842 的卡可用 44,967.00 元。', source) == []
    assert kinds('尾号 7777 的卡可用 44,967.00 元。', source) == ['tail']


def test_dates_counts_and_assistant_history_are_not_a_basis_or_a_claim():
    source = rn.build_pool([{'role': 'assistant', 'content': '你的余额是 88,888.00 元'},
                            {'role': 'user', 'content': '再说一遍'}])
    assert kinds('11月30日有 3 项订阅，第 2 笔在 09:00。', source) == []
    assert kinds('你的余额是 88,888.00 元。', source) == ['money']


class ScriptedClient:
    """Streams scripted replies in small chunks the way the real client calls on_delta."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def generate_text(self, *, messages, max_tokens, on_delta=None):
        self.calls.append({'messages': messages, 'streamed': on_delta is not None})
        text = self.replies.pop(0)
        if on_delta is not None:
            for start in range(0, len(text), 5):
                await on_delta(text[start:start + 5])
        return SimpleNamespace(data=text)


def context_messages():
    return [{'role': 'user', 'content': '我余额够不够转300？'},
            {'role': 'system', 'content': '工具返回资料：' + json.dumps(OVERVIEW)}]


@pytest.mark.asyncio
async def test_failed_check_returns_error_to_model_and_uses_rewrite():
    pushed = []

    async def on_delta(text):
        pushed.append(text)

    client = ScriptedClient('余额足够。可用余额合计 54,968 元，可以转账。',
                            '余额足够。可用余额合计 54,967.00 元，可以转账。')
    with execution(subject_user_id='U-NUM') as audit:
        text = await rn.generate_checked(client, context_messages(), max_tokens=100, on_delta=on_delta)
        events = [e for e in audit.pending if e['action'] == 'answer.number_check']
    assert text == '余额足够。可用余额合计 54,967.00 元，可以转账。'
    correction = client.calls[1]['messages'][-1]['content']
    assert '54,968 元' in correction and client.calls[1]['messages'][-2]['content'].startswith('余额足够')
    assert client.calls[0]['streamed'] and not client.calls[1]['streamed']
    # Only the sentence verified before the wrong number reached the client.
    assert ''.join(pushed) == '余额足够。'
    assert events[0]['outcome'] == 'rewritten' and events[0]['facts']['count'] == 1 and events[0]['facts']['checks'] == ['money']
    assert '54,968' not in json.dumps(events, ensure_ascii=False, default=str)


@pytest.mark.asyncio
async def test_grounded_reply_streams_whole_text_without_rewrite():
    pushed = []

    async def on_delta(text):
        pushed.append(text)

    reply = '可用余额合计 54,967.00 元。\n其中 ****8842 可用 44,967.00 元，结尾没有句号'
    client = ScriptedClient(reply)
    assert await rn.generate_checked(client, context_messages(), max_tokens=100, on_delta=on_delta) == reply
    assert ''.join(pushed) == reply and len(client.calls) == 1


@pytest.mark.asyncio
async def test_rewrites_exhausted_raise_for_fallback():
    client = ScriptedClient(*['可用余额 99,999.00 元。'] * (rn.MAX_REWRITES + 1))
    with execution(subject_user_id='U-NUM') as audit:
        with pytest.raises(rn.ReplyNumbersUngrounded) as raised:
            await rn.generate_checked(client, context_messages(), max_tokens=100)
        events = [e for e in audit.pending if e['action'] == 'answer.number_check']
    assert len(client.calls) == rn.MAX_REWRITES + 1
    assert raised.value.problems[0].raw == '99,999.00 元'
    assert events[0]['outcome'] == 'fallback' and events[0]['error_code'] == 'REPLY_NUMBERS_UNGROUNDED'


LOSS = {'positions': [{'product_name': '华夏成长混合', 'cost': {'fen': 1044872}, 'pnl': {'fen': -44095}}]}


def test_markdown_emphasis_does_not_break_a_formula():
    """加粗、行内代码只是排版：算式照常识别；卡号掩码 ****8842 的尾号仍要核对。"""
    source = pool(LOSS, user='亏损超过3%就先别动')
    assert kinds('亏损比例 440.95 ÷ 10,448.72 ≈ **4.22%**，已超过 3%。', source) == []
    assert kinds('亏损比例 `440.95 ÷ 10,448.72 = 4.22%`。', source) == []
    assert kinds('亏损比例 440.95 ÷ 10,448.72 ≈ **4.30%**。', source) == ['formula']
    assert kinds('卡号 ****7777 的卡。', pool(OVERVIEW)) == ['tail']
    assert kinds('卡号 **8842** 的卡。', pool(OVERVIEW)) == []


def test_a_number_may_rest_on_a_formula_later_in_the_same_reply():
    """先写结论“约 4.22%”、后面再给算式时，前一句以该算式结果为依据；算式本身仍须成立。"""
    source = pool(LOSS)
    assert kinds('浮亏 ¥440.95（约4.22%）。亏损比例 440.95 ÷ 10,448.72 ≈ 4.22%。', source) == []
    assert kinds('浮亏约 4.22%。亏损比例 440.95 ÷ 10,448.72 ≈ 4.30%。', source) == ['percent', 'formula']
    assert kinds('浮亏约 4.22%。', source) == ['percent']


@pytest.mark.asyncio
async def test_streaming_holds_a_sentence_until_a_later_formula_grounds_it():
    pushed = []

    async def on_delta(text):
        pushed.append(text)

    messages = [{'role': 'user', 'content': '华夏成长混合亏了多少？'},
                {'role': 'system', 'content': '工具返回资料：' + json.dumps(LOSS)}]
    reply = '浮亏 ¥440.95（约**4.22%**）。计算：440.95 ÷ 10,448.72 ≈ **4.22%**。'
    client = ScriptedClient(reply)
    assert await rn.generate_checked(client, messages, max_tokens=100, on_delta=on_delta) == reply
    assert ''.join(pushed) == reply and len(client.calls) == 1
