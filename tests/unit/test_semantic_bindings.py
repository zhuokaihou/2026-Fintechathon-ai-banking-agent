import pytest
from backend.app.services.ai.semantic_bindings import (
    canonical_text,ordinals,resolve_object,card_frame,
    bind_tool_reference,REFERENCE_TOOLS)
from backend.app.services.ai.parameter_grounding import require_value,require_cash_role,validate_tool_parameters


@pytest.mark.parametrize('text',['总投资金额20000元','总投资２万元','总投入两万元','总额20000元'])
def test_total_uses_longest_semantic_field_not_invest_substring(text):
    require_value('20000',text)
    assert require_cash_role('total','20000',text)=='total'


@pytest.mark.parametrize('text,expected',[('保留现金5000元','reserve'),('本次投资金额5000元','invest'),
    ('总投资金额5000元','total'),('这回拿5000元做点理财','invest')])
def test_meaning_is_not_limited_to_a_fixed_field_whitelist(text,expected):
    assert require_cash_role(expected,'5000',text)==expected


@pytest.mark.parametrize('text',['我有20000元','现有20000元','总投资金额20000元'])
def test_cash_role_uses_structured_field_after_numeric_validation(text):
    assert require_cash_role('invest','20000',text)=='invest'


@pytest.mark.parametrize('raw',['第一只','第1个','第１支','第 一 张','第一笔','第一项'])
def test_reference_spelling_does_not_change_identity(raw):
    rows=[{'id':'opaque:A','name':'甲A'},{'id':'opaque:B','name':'甲C'}]
    assert resolve_object(raw,rows)['id']=='opaque:A'


@pytest.mark.parametrize('raw',['第0个','第三个','甲','第一个和第二个','这只'])
def test_invalid_or_ambiguous_references_do_not_pick_first(raw):
    with pytest.raises(ValueError):resolve_object(raw,[{'id':'A','name':'甲A'},{'id':'B','name':'甲C'}])


def test_manual_view_has_priority_and_omitted_field_requires_focus():
    card={'task_id':'one','version':3,'command':{'cash_field':'reserve','cash_yuan':'100'},
          'view_context':{'cash_field':'investment','cash_yuan':'300'}}
    frame=card_frame(card,focused_stage='budget')
    assert frame.focused_field=='invest' and frame.inherit(None,'cash_yuan')=='300'
    assert require_cash_role(None,'500','改成500',frame.focused_field)=='invest'
    assert require_cash_role(None,'500','改成500') is None
    assert card_frame(card,focused_stage='amounts').focused_field is None
    assert require_cash_role('reserve','500','改成500','invest')=='reserve'
    assert require_cash_role('invest','500','改成500')=='invest'
    from backend.app.services.ai.wealth_steps import parameter_stage
    prior={**card,'command':{**card['command'],'kind':'planning','products':[]}}
    assert parameter_stage(prior,{'kind':'planning','products':[],'cash_field':'invest','cash_yuan':'500'},'trade')=='budget'
    assert parameter_stage(prior,{'kind':'planning','products':[],'cash_field':'invest','cash_yuan':'300.00'}) is None


@pytest.mark.parametrize('message',['不要投入100元','不是保留100元',
    '投入200元','查看000100基金'])
def test_numeric_value_cannot_be_fabricated_or_negation_stripped(message):
    with pytest.raises(ValueError):require_value('100',message)


@pytest.mark.parametrize('text,value,unit',[('赎回一半','50','percent'),('赎回百分之五十','50','percent'),
    ('赎回５０％','50','percent'),('保留20,000元','20000','money')])
def test_equivalent_numeric_expressions_keep_exact_values(text,value,unit):
    require_value(value,text,unit=unit)


@pytest.mark.parametrize('tool',list(REFERENCE_TOOLS))
def test_shared_tool_adapter_resolves_only_current_server_snapshot(tool):
    field,providers,_=REFERENCE_TOOLS[tool]
    rows=[{field:'one'},{field:'two'}]
    values={field:'第二个'}
    trace=[{'name':providers[0],'result':{'data':{'items':rows}}}]
    assert bind_tool_reference(tool,values,'看看第二个',trace)[field]=='two'
    with pytest.raises(ValueError):bind_tool_reference(tool,values,'看看第二个',[])
    with pytest.raises(ValueError):bind_tool_reference(tool,{**values,field:'one'},'第二个',trace)
    with pytest.raises(ValueError):bind_tool_reference(tool,values,'第二个',trace+[{'name':providers[0],'result':{'error':'FAILED'}}])


def test_card_operation_keeps_model_selected_internal_id_without_regex_rebinding():
    trace=[{'name':'list_cards','result':{'data':{'items':[{'card_id':'C1'},{'card_id':'C2'}]}}}]
    values={'action':'create','card_type':'card_operation','card_operation':{'set':{'action':'card_lock','card_id':'C1'}}}
    assert 'manage_task_card' not in REFERENCE_TOOLS
    assert bind_tool_reference('manage_task_card',values,'请锁定第二张卡',trace)==values


def test_reference_normalization_does_not_change_internal_ids():
    assert canonical_text('Ａ C')=='ac'
    assert ordinals('2026年第二季度的流水')==[]
    assert ordinals('不要第二张，选第一张')==[1]
    assert not ordinals('不要第一只')
    with pytest.raises(ValueError):resolve_object('opaque:a',[{'id':'opaque:A','name':'甲基金'}])


def test_card_amounts_are_not_checked_against_message_text():
    validate_tool_parameters('manage_task_card',
                             {'action':'create','card_type':'card_operation','card_operation':{'set':{
                                 'action':'card_set_transaction_limits','daily_txn_limit':'100'}}},
                             '调整这张卡的交易限额')
def test_product_number_and_chinese_comma_never_become_thousands_amount():
    from backend.app.services.ai.parameter_grounding import require_value,explicit_numbers
    from decimal import Decimal
    for text in ('申购模拟远山·现金快取01，100元','申购B017,100元','购买产品01,100元'):
        require_value('100',text)
        assert explicit_numbers(text)=={Decimal('100')}
    require_value('1234.56','投资1,234.56元')
