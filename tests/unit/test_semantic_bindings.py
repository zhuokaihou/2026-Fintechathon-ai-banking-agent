import pytest
from backend.app.services.ai.semantic_bindings import (
    canonical_text,ordinals,resolve_object,card_frame,
    bind_tool_reference,REFERENCE_TOOLS)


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
    assert card_frame(card,focused_stage='amounts').focused_field is None
    from backend.app.services.ai.wealth_steps import parameter_stage
    prior={**card,'command':{**card['command'],'kind':'planning','products':[]}}
    assert parameter_stage(prior,{'kind':'planning','products':[],'cash_field':'invest','cash_yuan':'500'},'trade')=='budget'
    assert parameter_stage(prior,{'kind':'planning','products':[],'cash_field':'invest','cash_yuan':'300.00'}) is None


@pytest.mark.parametrize('tool',list(REFERENCE_TOOLS))
def test_shared_tool_adapter_resolves_only_current_server_snapshot(tool):
    field,providers,_=REFERENCE_TOOLS[tool]
    rows=[{field:'one'},{field:'two'}]
    values={field:'第二个'}
    trace=[{'name':providers[0],'result':{'data':{'items':rows}}}]
    assert bind_tool_reference(tool,values,'看看第二个',trace)[field]=='two'
    with pytest.raises(ValueError):bind_tool_reference(tool,values,'看看第二个',[])
    # 只按模型给出的引用值核对，不再从用户原话里找序号与之比对。
    assert bind_tool_reference(tool,{**values,field:'one'},'第二个',trace)[field]=='one'
    with pytest.raises(ValueError):bind_tool_reference(tool,values,'第二个',trace+[{'name':providers[0],'result':{'error':'FAILED'}}])


def test_card_operation_keeps_model_selected_internal_id_without_regex_rebinding():
    trace=[{'name':'list_cards','result':{'data':{'items':[{'card_id':'C1'},{'card_id':'C2'}]}}}]
    values={'action':'create','card_type':'card_operation','card_operation':{'set':{'action':'card_lock','card_id':'C1'}}}
    assert 'manage_task_card' not in REFERENCE_TOOLS
    assert bind_tool_reference('manage_task_card',values,'请锁定第二张卡',trace)==values


def test_reference_normalization_does_not_change_internal_ids():
    assert canonical_text('Ａ C')=='ac'
    assert ordinals('2026年第二季度的流水')==[]
    # 序号只做格式解析，不判断否定词。
    assert ordinals('第二张，第一张')==[2,1]
    with pytest.raises(ValueError):resolve_object('opaque:a',[{'id':'opaque:A','name':'甲基金'}])
