"""NOVA persists a task graph and executes tools within ready nodes."""
import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.models import Base
from backend.app.models.nova_conversation import NovaConversationORM, NovaConversationMessageORM
from backend.app.schemas.nova import PageContext
from backend.app.services.ai import graph_runner, nova, nova_runtime, task_graph, task_graph_status
from backend.app.services.ai.llm import LLMError
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.services.bank import nova_task_graphs
from backend.app.services.bank.nova_conversations import ConversationError
from backend.app.services.bank.nova_conversations import _encrypt

DOMAINS = {"bills", "scheduled_tasks"}


def node(node_id, goal, kind="query", domains=(), depends_on=()):
    return task_graph.TaskNode(id=node_id, goal=goal, kind=kind, domains=list(domains),
                               depends_on=list(depends_on), done_when=goal + "完成")


def draft(*nodes, graph="new1", **changes):
    """A space delta adding the given nodes to one graph (a new one unless an existing graph_id is given)."""
    return task_graph.SpaceDelta(new_nodes=[task_graph.SpaceNode(graph=graph, **item.model_dump()) for item in nodes],
                                 rationale="先查后定", **changes)


def delta(**changes):
    return task_graph.SpaceDelta(rationale="更新任务空间", **changes)


def only(result):
    assert len(result["task_graphs"]) == 1
    return result["task_graphs"][0]


BUDGET_NODES = (
    node("n1", "汇总本月支出", domains=["bills"]),
    node("n2", "查看现有预算", domains=["bills"]),
    node("n3", "给出下月预算建议", kind="answer", depends_on=["n1", "n2"]),
    node("n4", "设定下周执行的定时任务并锁定资金", kind="prepare", domains=["scheduled_tasks"],
         depends_on=["n3"]),
)
BUDGET_PLAN = draft(*BUDGET_NODES)


def current_node(messages):
    """The node the runner points at: the latest '当前节点' marker in the shared conversation."""
    marker = next(item['content'] for item in reversed(messages)
                  if item['role'] == 'system' and item['content'].startswith('当前节点：'))
    scope, _ = json.JSONDecoder().raw_decode(marker.split('当前节点：', 1)[1])
    return scope['current_node_id']


def tool_message(call_id, name, arguments):
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments)}}


def finish(call_id, status='complete'):
    return {'role': 'assistant', 'content': None,
            'tool_calls': [tool_message(call_id, 'finish_node', {'status': status, 'reason': '目标已达成'})]}


async def record_turn(context, request_id):
    context.db.add(NovaConversationMessageORM(
        message_id='message-' + request_id, conversation_id=context.session_id,
        request_id=request_id, sequence=0, position=0, role='user',
        content_ciphertext=_encrypt('已记录的请求')))
    await context.db.commit()



def card_type(call):
    """统一任务卡工具调用所针对的卡片类型。"""
    import json as _json
    if call['function']['name'] != 'manage_task_card':
        return None
    arguments = call['function']['arguments']
    return (_json.loads(arguments) if isinstance(arguments, str) else arguments).get('card_type')

@pytest_asyncio.fixture
async def context():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        db.add(NovaConversationORM(conversation_id="graph-session", user_id="u1", title_ciphertext="test"))
        await db.commit()
        yield ToolContext("u1", db, PageContext(), original_message="规划", request_id="r1",
                          session_id="graph-session")
    await engine.dispose()



@dataclass
class PlannedCall:
    """测试用的节点工具调用脚本：模型在节点中依次发出的工具名与参数。"""
    name: str
    arguments: dict = field(default_factory=dict)


async def latest_snapshot(db, user_id, session_id):
    """本会话最近一次保存的任务图快照；没有则为 None。"""
    from sqlalchemy import select
    from backend.app.models.nova_task_graph import NovaTaskGraphORM as Snapshot
    row = await db.scalar(select(Snapshot).where(Snapshot.user_id == user_id, Snapshot.session_id == session_id)
                          .order_by(Snapshot.created_at.desc(), Snapshot.snapshot_id.desc()).limit(1))
    return nova_task_graphs._decode(row) if row else None

class GraphModel:
    def __init__(self, graphs, *, calls=(), node_calls=None):
        self.graphs, self.calls = list(graphs), list(calls)
        self.node_calls = node_calls or {}
        self.graph_prompts = []
        self.graph_contexts = []
        self.node_prompts = []
        self.native_counts = {}

    async def generate_structured(self, **kwargs):
        schema = kwargs["schema"]
        if schema is task_graph.SpaceDelta:
            self.graph_prompts.append(kwargs["messages"][-1]["content"])
            self.graph_contexts.append(kwargs['messages'])
            value = self.graphs.pop(0)
            if isinstance(value, Exception):
                raise value
            return SimpleNamespace(data=value)
        scope = next((item['content'] for item in reversed(kwargs['messages'])
                      if item['role'] == 'system' and item['content'].startswith('仅执行当前任务图节点；')), '')
        node_id = json.loads(scope.split('：', 1)[1])['current_node_id'] if scope else None
        if node_id:
            self.node_prompts.append(node_id)
        calls = self.node_calls.get(node_id, self.calls)
        return SimpleNamespace(data=schema(calls=calls))

    async def generate_with_tools(self, **kwargs):
        assert kwargs['tools'][-1]['function']['name'] == 'finish_node'
        node_id = current_node(kwargs['messages'])
        self.node_prompts.append(node_id)
        count = self.native_counts.get(node_id, 0)
        self.native_counts[node_id] = count + 1
        calls = self.node_calls.get(node_id, self.calls) if count == 0 else []
        if not calls:
            return SimpleNamespace(data=finish(f'{node_id}-{count}-finish'))
        return SimpleNamespace(data={'role': 'assistant', 'content': None, 'tool_calls': [
            tool_message(f'{node_id}-{count}-{i}', call.name, call.arguments) for i, call in enumerate(calls)]})

    async def generate_text(self, **kwargs):
        return SimpleNamespace(data="已按计划处理。")


@pytest.mark.asyncio
async def test_runner_receives_scoped_native_transfer_contract(context, monkeypatch):
    arguments = {
        'action': 'create',
        'card_type': 'transfer',
        'transfer': {'set': {'amount_fen': 1000, 'note': '午餐'}},
    }
    call = {'name': 'manage_task_card', 'arguments': arguments}
    transfer = node('n1', '准备转账草稿', kind='prepare', domains=['transfer'])
    plan = draft(transfer)
    executed = []

    async def execute(args, _context):
        executed.append(args.model_dump(mode='json', exclude_unset=True))
        return {'card': {'card_id': 'test-card', 'card_type': 'transfer', 'status': 'DRAFT'}}

    class ContractModel(GraphModel):
        async def generate_with_tools(self, **kwargs):
            schema = next(tool['function']['parameters'] for tool in kwargs['tools']
                          if tool['function']['name'] == 'manage_task_card')
            assert 'transfer' in schema['properties']
            fields = schema['$defs']['TransferFieldValues']['properties']
            assert 'amount_fen' in fields and 'recipient_phone' not in fields
            return await super().generate_with_tools(**kwargs)

    monkeypatch.setitem(nova.TOOL_REGISTRY['manage_task_card'], 'execute', execute)
    model = ContractModel([plan], calls=[PlannedCall(**call)])
    await nova_runtime.chat('准备一笔10元的转账草稿，备注午餐', [], model=model, context=context)
    assert executed == [arguments]


def test_check_rejects_invalid_graphs_and_keeps_valid_domains():
    nodes, errors = task_graph.check(list(BUDGET_NODES), DOMAINS)
    assert errors == []
    assert nodes[3]["domains"] == ["scheduled_tasks"]
    assert all("dropped_domains" not in item for item in nodes)
    assert task_graph.levels(nodes) == {"n1": 0, "n2": 0, "n3": 1, "n4": 2}
    assert task_graph.is_complex(task_graph.levels(nodes))

    # A chain, even with a shortcut edge, runs one step after another: a simple task.
    chain, _ = task_graph.check([node("n1", "a"), node("n2", "b", depends_on=["n1"]),
                                 node("n3", "c", depends_on=["n1", "n2"])], DOMAINS)
    assert not task_graph.is_complex(task_graph.levels(chain))
    single, _ = task_graph.check([node("n1", "a")], DOMAINS)
    assert not task_graph.is_complex(task_graph.levels(single))

    _, errors = task_graph.check([node("n1", "a", depends_on=["n2"]), node("n2", "b", depends_on=["n1"])], DOMAINS)
    assert errors == ["依赖关系存在环"]
    _, errors = task_graph.check([node("n1", "a", depends_on=["n1", "n9"]), node("n1", "b")], DOMAINS)
    assert "节点编号重复" in errors and "n1 依赖自身" in errors and any("n9" in error for error in errors)
    invalid, errors = task_graph.check([node("n1", "a", domains=["bills", "astrology"])], DOMAINS)
    assert invalid == [] and errors == ["n1 包含未知业务域 ['astrology']"]
    # 等待本人确认归属 prepare 节点，不再是单独的节点类型。
    with pytest.raises(ValidationError):
        node('n1', '等待确认', kind='await_user', domains=['scheduled_tasks'])


class SameRoundModel(GraphModel):
    """节点第一次回复就把业务工具与 finish_node 一起发出；之后每次回复只发 finish_node(complete)。"""

    def __init__(self, graphs, *, first_status='complete'):
        super().__init__(graphs)
        self.first_status = first_status
        self.seen = []

    async def generate_with_tools(self, **kwargs):
        node_id = current_node(kwargs['messages'])
        count = self.native_counts.get(node_id, 0)
        self.native_counts[node_id] = count + 1
        self.seen.append(list(kwargs['messages']))
        if count:
            return SimpleNamespace(data=finish(f'{node_id}-{count}-finish'))
        return SimpleNamespace(data={'role': 'assistant', 'content': None, 'tool_calls': [
            tool_message(f'{node_id}-0-0', 'get_bill_analysis', {}),
            tool_message(f'{node_id}-0-finish', 'finish_node', {'status': self.first_status, 'reason': '一步即可'})]})


@pytest.mark.asyncio
@pytest.mark.parametrize('tool_result, first_status, rounds, reason', [
    ({'data': {'total_fen': 1}}, 'complete', 1, None),
    # 只有报错：驳回后单独的 complete 也过不了常规核验，直到节点轮数用完判失败。
    ({'error': 'BILL_UNAVAILABLE', 'message': '账单暂不可用'}, 'complete', graph_runner.MAX_NODE_STEPS,
     'BILL_UNAVAILABLE'),
    ({'data': {}, 'rejected_fields': ['收款号码（须本人在卡片上填写）']}, 'complete', 2, '未写入：收款号码'),
    ({'data': {'total_fen': 1}}, 'failed', 2, '不能判定失败'),
])
async def test_same_round_finish_is_accepted_only_when_the_round_fully_succeeded(
        context, monkeypatch, tool_result, first_status, rounds, reason):
    """同轮收尾省掉单独一轮；本轮有报错或丢弃字段时驳回，模型看到结果后再决定。"""
    async def execute(call, _context):
        return tool_result

    monkeypatch.setattr(nova, "execute_tool", execute)
    model = SameRoundModel([draft(node('n1', '汇总本月支出', domains=['bills']))], first_status=first_status)
    result = await nova_runtime.chat("看本月支出", [], model=model, context=context)
    assert model.native_counts['n1'] == rounds
    graph = only(result)
    # 驳回后第二轮的 complete 走常规核验：有成功结果即 done，只有报错则仍不能完成，最终失败。
    expected = 'failed' if 'error' in tool_result else 'done'
    assert graph['nodes'][0]['status'] == expected
    if reason:
        verdict = next(json.loads(m['content']) for m in model.seen[1]
                       if m.get('role') == 'tool' and m.get('tool_call_id') == 'n1-0-finish')
        assert verdict['accepted'] is False and reason in verdict['reason']


@pytest.mark.asyncio
async def test_runtime_executes_ready_graph_nodes_and_persists_before_tools(context, monkeypatch):
    executed = []

    async def execute(call, _context):
        executed.append(call["function"]["name"])
        saved = await latest_snapshot(context.db, 'u1', 'graph-session')
        assert saved and saved['kind'] == 'space' and saved['graphs'][0]['execution_mode'] == 'bound'
        return {"data": {"totals": {"consumption_fen": 12345}}}

    monkeypatch.setattr(nova, "execute_tool", execute)
    events = []

    async def on_event(event):
        events.append(event)

    plan = draft(node('n1', '汇总本月支出', domains=['bills']),
                 node('n2', '查看现有预算', domains=['bills']),
                 node('n3', '给出预算建议', kind='answer', depends_on=['n1', 'n2']))
    model = GraphModel([plan], node_calls={
        'n1': [PlannedCall(name='get_bill_analysis', arguments={})],
        'n2': [PlannedCall(name='get_budget_status', arguments={})]})
    result = await nova_runtime.chat("看本月支出和现有预算，再给出建议", [], model=model,
                                     context=context, on_event=on_event)

    assert sorted(executed) == ['get_bill_analysis', 'get_budget_status']
    plan_event = next(event for event in events if event["type"] == "plan")
    assert [n["id"] for n in plan_event["graphs"][0]["nodes"]] == ["n1", "n2", "n3"]
    assert plan_event["graphs"][0]["state"] == "planned"
    assert all(n["status"] == "planned" for n in plan_event["graphs"][0]["nodes"])
    graph = only(result)
    assert graph["complex"] and graph["version"] == 1 and graph["request_id"] == "r1" and graph["outcome"] == "completed"
    assert {n["id"]: n["status"] for n in graph["nodes"]} == {'n1': 'done', 'n2': 'done', 'n3': 'done'}
    assert graph["state"] == "completed"
    assert sorted(item['node_id'] for item in result['tool_calls'] if item.get('node_id')) == ['n1', 'n2']
    assert "目前没有未结束的任务图" in model.graph_prompts[0]

    restored = await nova_task_graphs.graphs(context.db, "u1", "graph-session")
    assert [(g["graph_id"], g["version"]) for g in restored] == [(graph["graph_id"], 1)]
    with pytest.raises(ConversationError):
        await nova_task_graphs.graphs(context.db, "someone-else", "graph-session")

    replay = await nova_runtime.chat('重试', [], model=GraphModel([]), context=context)
    assert [item['name'] for item in replay['tool_calls'] if item.get('node_id')] == []
    assert sorted(executed) == ['get_bill_analysis', 'get_budget_status']

    from backend.app.services.bank import nova_conversations
    await nova_conversations.remove(context.db, "u1", "graph-session")
    assert await latest_snapshot(context.db, "u1", "graph-session") is None


@pytest.mark.asyncio
async def test_turn_unrelated_to_tasks_answers_without_touching_the_space(context):
    class DirectModel(GraphModel):
        async def generate_with_tools(self, **kwargs):
            raise AssertionError('直接回答不提供任何工具')

        async def generate_text(self, **kwargs):
            assert 'tools' not in kwargs
            return SimpleNamespace(data='你好，现在是北京时间。')

    model = DirectModel([delta(direct_reply=True)])
    result = await nova_runtime.chat("你好，现在几点", [], model=model, context=context)
    assert result['reply'] == "你好，现在是北京时间。" and 'task_graphs' not in result
    assert not [item for item in result['tool_calls'] if not item.get('internal') and item['name'] != 'llm_finish_tool']
    assert await latest_snapshot(context.db, "u1", "graph-session") is None

    # Mixing the flag with real updates is repaired; a repeat keeps the updates and drops the flag.
    mixed = draft(node("n1", "查看账单", domains=["bills"]), direct_reply=True)
    _, errors = task_graph.apply(bound_space(), mixed, CATALOG, "r2")
    assert errors and 'direct_reply' in errors[0]
    updated, clarification, direct = await task_graph.update(GraphModel([mixed, mixed]), [], CATALOG,
                                                             bound_space(), "r2")
    assert not direct and clarification is None and len(updated['graphs']) == 1


@pytest.mark.asyncio
async def test_support_handoff_greets_without_executing_a_task(context):
    model = GraphModel([delta(direct_reply="support")])
    result = await nova_runtime.chat("这件事请找个人来帮我", [], model=model, context=context)
    assert result['sender'] == 'support' and result['tool_calls'] == []
    number = result['reply'].removeprefix('您好，工号').removesuffix('为您服务。有什么可以帮您的吗？')
    assert len(number) == 4 and number.isdecimal()
    assert await latest_snapshot(context.db, "u1", "graph-session") is None


@pytest.mark.asyncio
async def test_scope_gate_runs_beside_planning_and_blocks_before_any_effect(context, monkeypatch):
    """护栏与规划并行：规划模型调用可先行，但落库、执行、推送事件、回复与收尾都等护栏放行。"""
    executed, events, finished = [], [], []

    async def execute(call, _context):
        executed.append(call["function"]["name"])
        return {"data": {}}

    async def finish(*args, **kwargs):
        finished.append(kwargs)
        return {}

    async def on_event(event):
        events.append(event)

    monkeypatch.setattr(nova, "execute_tool", execute)
    monkeypatch.setattr(nova_runtime, "llm_finish_tool", finish)
    guide = {'reply': '我只办理银行业务。', 'mode': 'model', 'tool_calls': []}

    for planned in (BUDGET_PLAN, delta(clarification='是要改哪张卡？'), delta(direct_reply=True)):
        release = asyncio.Event()

        async def gate():
            await release.wait()
            return guide

        model = GraphModel([planned])
        task = asyncio.create_task(nova_runtime.chat("规划", [], model=model, context=context,
                                                     on_event=on_event, scope_gate=gate))
        for _ in range(400):  # 规划前有几次数据库读取（aiosqlite 走线程），给足时间
            if model.graph_prompts:
                break
            await asyncio.sleep(0.005)
        assert model.graph_prompts, "规划应在护栏结果出来之前就开始"
        await asyncio.sleep(0)
        assert not task.done() and events == []
        release.set()
        with pytest.raises(nova_runtime.ScopeBlocked) as stop:
            await task
        assert stop.value.reply is guide
        assert executed == [] and events == [] and finished == []
        assert await latest_snapshot(context.db, "u1", "graph-session") is None

    # 规划调用失败而护栏拦截时，按护栏回复处理。
    async def blocking_gate():
        return guide
    with pytest.raises(nova_runtime.ScopeBlocked):
        await nova_runtime.chat("规划", [], model=GraphModel([LLMError("MODEL_UNAVAILABLE")]),
                                context=context, scope_gate=blocking_gate)

    async def passing_gate():
        return None
    result = await nova_runtime.chat("规划", [], model=GraphModel([BUDGET_PLAN]), on_event=on_event,
                                     context=replace(context, request_id="r2"), scope_gate=passing_gate)
    assert len(only(result)["nodes"]) == 4 and any(event["type"] == "plan" for event in events)


@pytest.mark.asyncio
async def test_invalid_graph_gets_one_repair_round_and_failure_stops_execution(context):
    cyclic = draft(node("n1", "a", depends_on=["n2"]), node("n2", "b", depends_on=["n1"]))
    model = GraphModel([cyclic, BUDGET_PLAN])
    result = await nova_runtime.chat("规划", [], model=model, context=context)
    assert "依赖关系存在环" in model.graph_prompts[1]
    assert len(only(result)["nodes"]) == 4

    model = GraphModel([cyclic, cyclic])
    result = await nova_runtime.chat("规划", [], model=model, context=replace(context, request_id="r2"))
    assert 'task_graphs' not in result and '尚未执行任何业务操作' in result['reply']
    assert all(item['name'] not in {'manage_task_card', 'prepare_bill_change'} for item in result['tool_calls'])

    unknown = draft(node("n1", "查看账单", domains=["bills", "astrology"]))
    model = GraphModel([unknown, BUDGET_PLAN])
    result = await nova_runtime.chat("规划", [], model=model, context=replace(context, request_id="r5"))
    assert "未知业务域" in model.graph_prompts[1]
    assert all("dropped_domains" not in item and "astrology" not in item["domains"]
               for item in only(result)["nodes"])

    model = GraphModel([unknown, unknown])
    result = await nova_runtime.chat("规划", [], model=model, context=replace(context, request_id="r6"))
    assert 'task_graphs' not in result and '尚未执行任何业务操作' in result['reply']

    model = GraphModel([LLMError("MODEL_SCHEMA_INVALID"), BUDGET_PLAN])
    result = await nova_runtime.chat("规划", [], model=model, context=replace(context, request_id="r4"))
    assert "不要添加额外字段" in model.graph_prompts[1] and len(only(result)["nodes"]) == 4

    # 修正轮带上具体的校验错误，模型才知道该改哪里（例如节点过多要合并）。
    issue = "new_nodes: List should have at most 16 items after validation, not 18"
    model = GraphModel([LLMError("MODEL_SCHEMA_INVALID", detail=issue), BUDGET_PLAN])
    result = await nova_runtime.chat("规划", [], model=model, context=replace(context, request_id="r7"))
    assert issue in model.graph_prompts[1] and f"最多 {task_graph.MAX_NODES} 个" in model.graph_prompts[1]
    assert len(only(result)["nodes"]) == 4

    model = GraphModel([LLMError("MODEL_UNAVAILABLE")])
    result = await nova_runtime.chat("规划", [], model=model, context=replace(context, request_id="r3"))
    assert 'task_graphs' not in result and '尚未执行任何业务操作' in result['reply']


def bound_space(*graphs):
    space = task_graph.empty_space()
    space['graphs'] = [{"version": 1, "rationale": "旧规划", "execution_mode": "bound", "node_results": [], **graph}
                       for graph in graphs]
    return space


CATALOG = {"businesses": [{"domain": "bills", "name": "账单"}, {"domain": "transfer", "name": "转账"},
                          {"domain": "calendar", "name": "日程"}]}


def stored_node(*args, status, **kwargs):
    return {**node(*args, **kwargs).model_dump(), "status": status}


def test_delta_references_must_exist_in_the_space():
    space = bound_space({"graph_id": "TG-old", "nodes": [stored_node("n1", "查询账单", domains=["bills"],
                                                                     status="waiting_user")]})
    _, errors = task_graph.apply(space, delta(continue_graphs=["TG-other"]), CATALOG, "r2")
    assert any("TG-other" in error for error in errors)
    _, errors = task_graph.apply(space, delta(node_updates=[task_graph.NodeUpdate(
        graph_id="TG-old", node_id="n9", action="reopen")]), CATALOG, "r2")
    assert any("n9" in error for error in errors)
    _, errors = task_graph.apply(space, draft(node("n2", "查询"), graph="TG-made-up"), CATALOG, "r2")
    assert any("TG-made-up" in error for error in errors)
    _, errors = task_graph.apply(space, delta(), CATALOG, "r2")
    assert errors and "没有任何更新" in errors[0]
    _, errors = task_graph.apply(space, delta(continue_graphs=["TG-old"], clarification="继续哪项？"), CATALOG, "r2")
    assert errors == ["填写 clarification 时不得同时修改任务空间"]


def test_new_node_joins_existing_graph_and_keeps_executed_work():
    space = bound_space({"graph_id": "TG-old", "nodes": [stored_node("n1", "已完成查询", domains=["astrology"],
                                                                     status="done")]})
    # The earlier node keeps its retired domain; only the newly added node must use a current one.
    updated, errors = task_graph.apply(space, draft(node("n2", "据此说明", kind="answer", depends_on=["n1"]),
                                                    graph="TG-old"), CATALOG, "r2")
    assert errors == []
    graph = task_graph.graph_of(updated, "TG-old")
    assert graph["version"] == 2 and statuses(graph) == {"n1": "done", "n2": "planned"}
    assert graph["nodes"][1]["level"] == 1 and updated["touched"] == ["TG-old"]
    assert [item["changed"] for item in task_graph.turn_graphs(updated)[0]["nodes"]] == [False, True]

    _, errors = task_graph.apply(space, draft(node("n1", "重复编号"), graph="TG-old"), CATALOG, "r2")
    assert any("新的编号" in error for error in errors)
    _, errors = task_graph.apply(space, draft(node("n2", "查星座", domains=["astrology"]), graph="TG-old"),
                                 CATALOG, "r2")
    assert any("未知业务域" in error for error in errors)


def test_node_updates_reopen_cancel_and_revise_only_unexecuted_nodes():
    space = bound_space({"graph_id": "TG-old", "nodes": [
        stored_node("n1", "查询账单", domains=["bills"], status="waiting_user"),
        stored_node("n2", "说明账单", kind="answer", depends_on=["n1"], status="planned"),
        stored_node("n3", "已完成查询", domains=["bills"], status="done")]})
    updated, errors = task_graph.apply(space, delta(node_updates=[
        task_graph.NodeUpdate(graph_id="TG-old", node_id="n1", action="reopen"),
        task_graph.NodeUpdate(graph_id="TG-old", node_id="n2", action="revise", goal="说明本月新增支出")]),
        CATALOG, "r2")
    assert errors == []
    graph = task_graph.graph_of(updated, "TG-old")
    assert statuses(graph) == {"n1": "planned", "n2": "planned", "n3": "done"}
    assert graph["nodes"][1]["goal"] == "说明本月新增支出"

    cancelled, errors = task_graph.apply(space, delta(node_updates=[
        task_graph.NodeUpdate(graph_id="TG-old", node_id="n2", action="cancel")]), CATALOG, "r2")
    assert errors == [] and statuses(task_graph.graph_of(cancelled, "TG-old"))["n2"] == "cancelled"
    _, errors = task_graph.apply(space, delta(node_updates=[
        task_graph.NodeUpdate(graph_id="TG-old", node_id="n3", action="reopen")]), CATALOG, "r2")
    assert errors and "已完成" in errors[0]


@pytest.mark.asyncio
async def test_cancelled_graph_requires_a_new_graph_after_model_repair():
    space = bound_space({"graph_id": "TG-old", "state": "partially_cancelled", "nodes": [
        {**stored_node("n1", "准备转账", kind="prepare", domains=["transfer"], status="cancelled"),
         "task_ids": ["T1"]}]})
    repeated = draft(node("n2", "准备转账", kind="prepare", domains=["transfer"]), graph="TG-old")
    fresh = draft(node("n1", "准备转账", kind="prepare", domains=["transfer"]))
    model = GraphModel([repeated, fresh])
    updated, clarification, _ = await task_graph.update(model, [], CATALOG, space, "r2")
    assert clarification is None
    assert 'TG-old' not in model.graph_prompts[0]
    assert '目前没有未结束的任务图' in model.graph_prompts[0]
    assert '不能续接' in model.graph_prompts[1]
    graph = task_graph.graph_of(updated, updated["touched"][0])
    assert graph['graph_id'] != "TG-old" and graph['version'] == 1
    assert graph['nodes'][0]['status'] == 'planned'
    assert task_graph.graph_of(updated, "TG-old")["version"] == 1


@pytest.mark.asyncio
async def test_runtime_planner_sees_live_cancellation_of_previous_card(context, monkeypatch):
    previous = {"graph_id": "TG-old", "version": 1, "rationale": "转账", "outcome": "waiting_user",
                "execution_mode": "bound", "nodes": [
                    {**node("n1", "准备转账", kind="prepare", domains=["transfer"]).model_dump(),
                     "status": "waiting_user", "task_ids": ["T1"]}]}
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'old-request', previous)
    await record_turn(context, 'old-request')

    async def card_states(_context):
        return {'T1': {'type': 'execute', 'state': 'cancelled'}}

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    model = GraphModel([draft(node('n1', '说明下一步', kind='answer'))])
    from backend.app.services.ai import history_scope
    history, scoped = await history_scope.apply(context, [])
    result = await nova_runtime.chat('接下来怎么办', history, model=model, context=scoped)
    context_text = ' '.join(item['content'] for item in model.graph_contexts[0])
    assert '"closed_task_index":' in context_text
    assert '"graph_id": "TG-old"' in context_text
    assert '"status": "cancelled"' not in context_text
    assert '"T1"' not in context_text
    assert only(result)['graph_id'] != previous['graph_id']


def test_adding_to_a_partially_cancelled_graph_preserves_its_branches():
    space = bound_space({"graph_id": "TG-old", "state": "partially_cancelled", "nodes": [
        {**stored_node("n1", "已撤销转账", kind="prepare", domains=["transfer"], status="cancelled"),
         "task_ids": ["T1"]},
        {**stored_node("n2", "准备日程", kind="prepare", domains=["calendar"], status="waiting_user"),
         "task_ids": ["C1"]}]})
    updated, errors = task_graph.apply(space, draft(node("n4", "日程确认后提醒", kind="answer", depends_on=["n2"]),
                                                    graph="TG-old"), CATALOG, "r2")
    assert errors == []
    assert statuses(task_graph.graph_of(updated, "TG-old")) == {
        'n1': 'cancelled', 'n2': 'waiting_user', 'n4': 'planned'}


TRANSFER_AND_CALENDAR = draft(
    node("n1", "查看本月账单", domains=["bills"]),
    node("n2", "准备给张三的转账", kind="prepare", domains=["transfer"]),
    node("n4", "转账后提醒我记账", kind="answer", depends_on=["n2"]),
    node("n5", "添加周五的聚餐日程", kind="prepare", domains=["calendar"]),
)


def _planned(value):
    nodes, _ = task_graph.check([task_graph.TaskNode.model_validate(item.model_dump(exclude={"graph"}))
                                 for item in value.new_nodes], {"accounts", "bills", "contacts", "transfer", "calendar"})
    depth = task_graph.levels(nodes)
    for item in nodes:
        item.update(level=depth[item["id"]], status="planned", domain_names=[])
    return {"graph_id": "TG-x", "version": 1, "request_id": "r1", "rationale": "", "nodes": nodes,
            "complex": True}


def statuses(graph):
    return {n["id"]: n["status"] for n in graph["nodes"]}


@pytest.mark.asyncio
async def test_failed_turn_graph_is_not_offered_as_a_continuation(context):
    orphan = _planned(draft(node('n1', '按可用资金的一半确定转账金额', domains=['accounts']),
                            node('n2', '创建转账任务卡', kind='prepare', domains=['transfer'],
                                 depends_on=['n1'])))
    orphan.update(graph_id='TG-failed', version=1, outcome='failed', execution_mode='bound')
    orphan['nodes'][0]['status'] = 'done'
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'failed-request', orphan)
    await context.db.commit()

    assert (await nova_task_graphs.space(context.db, 'u1', 'graph-session'))['graphs'] == []
    model = GraphModel([draft(node('n1', '说明当前请求', kind='answer'))])
    result = await nova_runtime.chat('给李四转账', [], model=model,
                                     context=replace(context, request_id='new-request',
                                                     original_message='给李四转账'))
    assert only(result)['graph_id'] != 'TG-failed'
    assert '目前没有未结束的任务图' in model.graph_prompts[0]
    assert '一半' not in ' '.join(str(item) for item in model.graph_contexts[0])


@pytest.mark.asyncio
async def test_unrecorded_revision_does_not_replace_last_visible_graph(context):
    visible = _planned(draft(node('n1', '查询余额', domains=['accounts'])))
    visible.update(graph_id='TG-visible', version=1, outcome='planned', execution_mode='bound')
    failed = {**visible, 'version': 2, 'rationale': '失败请求添加的金额'}
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'recorded-request', visible)
    await record_turn(context, 'recorded-request')
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'failed-request', failed)
    await context.db.commit()

    current = (await nova_task_graphs.space(context.db, 'u1', 'graph-session'))['graphs']
    assert len(current) == 1
    assert current[0]['version'] == 1


@pytest.mark.asyncio
async def test_unrecorded_turn_does_not_replace_the_visible_task_space(context):
    visible = task_graph.empty_space()
    visible.update(version=1, graphs=[{**_planned(draft(node('n1', '查询余额', domains=['accounts']))),
                                       'graph_id': 'TG-visible', 'execution_mode': 'bound'}])
    failed = {**visible, 'version': 2, 'rationale': '失败请求添加的金额'}
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'recorded-request', visible)
    await record_turn(context, 'recorded-request')
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'failed-request', failed)
    await context.db.commit()

    current = await nova_task_graphs.space(context.db, 'u1', 'graph-session')
    assert current['version'] == 1 and [graph['graph_id'] for graph in current['graphs']] == ['TG-visible']


def test_record_states_distinguish_cancelled_from_completed_cards():
    state = task_graph_status._record_state
    assert state({"type": "collection", "status": "CANCELLED", "completed": True}) == "cancelled"
    assert state({"type": "collection", "status": "SENT", "completed": True}) == "done"
    assert state({"type": "card", "status": "FORM", "completed": True}) == "cancelled"
    assert state({"type": "card", "status": "COMPLETED", "completed": True}) == "done"
    assert state({"type": "subscription", "status": "CANCELLED", "completed": True}) == "done"
    assert state({"type": "subscription", "status": "ACTIVE", "completed": True}) == "cancelled"
    assert state({"type": "shop", "status": "PAYMENT_CLOSED", "completed": True}) == "cancelled"
    assert state({"type": "calendar", "status": "PENDING", "completed": False}) == "waiting_user"


@pytest.mark.asyncio
async def test_graph_follows_a_card_cancelled_after_the_turn(context, monkeypatch):
    live = {}

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        name = call['function']['name']
        if card_type(call) == 'transfer':
            live['T1'] = {'type': 'execute', 'state': 'waiting_user'}
        elif card_type(call) == 'calendar':
            live['C1'] = {'type': 'calendar', 'state': 'waiting_user'}
        return {"data": {"task_opened": True}}

    monkeypatch.setattr(task_graph_status, "card_states", card_states)
    monkeypatch.setattr(nova, "execute_tool", execute)
    model = GraphModel([TRANSFER_AND_CALENDAR], node_calls={
        'n1': [PlannedCall(name='get_bill_analysis', arguments={})],
        'n2': [PlannedCall(name='manage_task_card', arguments={'action': 'create', 'card_type': 'transfer'})],
        'n5': [PlannedCall(name='manage_task_card', arguments={'action': 'create', 'card_type': 'calendar'})]})
    events = []

    async def on_event(event):
        events.append(event)

    result = await nova_runtime.chat("看账单，给张三转账，周五聚餐记日程", [], model=model,
                                     context=context, on_event=on_event)
    assert statuses(only(result))["n2"] == "waiting_user" and statuses(only(result))["n4"] == "blocked"
    streamed = [event["graphs"][0] for event in events if event["type"] == "plan"]
    assert streamed and any(node.get("task_ids") == ["T1"] for graph in streamed for node in graph["nodes"])
    assert all("tools" not in node and "error_reason" not in node for graph in streamed for node in graph["nodes"])

    stored = (await nova_task_graphs.graphs(context.db, "u1", "graph-session"))[0]
    assert {n["id"]: n.get("task_ids", []) for n in stored["nodes"]}["n2"] == ["T1"]
    live["T1"] = {"type": "execute", "state": "cancelled"}
    refreshed = task_graph_status.derive(stored, live)
    assert statuses(refreshed)['n2'] == 'cancelled'
    assert statuses(refreshed)['n4'] == 'skipped'
    assert statuses(refreshed)['n5'] == 'waiting_user' and refreshed['state'] == 'partially_cancelled'
    live['C1'] = {'type': 'calendar', 'state': 'done'}
    assert statuses(task_graph_status.derive(stored, live))['n5'] == 'done'

    from backend.app.routers.nova import _attach_state, task_graphs
    final = await _attach_state("u1", context.db, "graph-session", "r1", PageContext(), result)
    history = await task_graphs("graph-session", {"user_id": "u1"}, context.db)
    assert final["task_graphs"][0]["nodes"][1]["task_ids"] == ["T1"]
    assert statuses(history[0])["n5"] == "done"
    for graph in final["task_graphs"] + history:
        assert "execution_mode" not in graph
        assert all("tools" not in node and "error_reason" not in node for node in graph["nodes"])


@pytest.mark.asyncio
async def test_card_state_failure_stops_graph_before_preparing_a_card(context, monkeypatch):
    executed = []

    async def broken(_context):
        raise RuntimeError('card store unavailable')

    async def execute(call, _context):
        executed.append(call['function']['name'])
        return {'data': {'task_opened': True}}

    monkeypatch.setattr(task_graph_status, 'card_states', broken)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '准备转账', kind='prepare', domains=['transfer']))
    model = GraphModel([plan], calls=[PlannedCall(name='manage_task_card', arguments={})])
    result = await nova_runtime.chat('准备转账', [], model=model, context=context)
    assert executed == []
    assert only(result)['state'] == 'failed'
    assert '已停止后续步骤' in result['reply'] and '准备转账' in result['reply']


@pytest.mark.asyncio
async def test_tool_flush_error_rolls_back_before_recording_failed_graph(context, monkeypatch):
    async def broken_execute(_call, tool_context):
        tool_context.db.add(NovaConversationORM(conversation_id='graph-session', user_id='u1',
                                                title_ciphertext='duplicate'))
        await tool_context.db.flush()

    monkeypatch.setattr(nova, 'execute_tool', broken_execute)
    plan = draft(node('n1', '查询账单', domains=['bills']))
    model = GraphModel([plan], calls=[PlannedCall(name='get_bill_analysis', arguments={})])
    result = await nova_runtime.chat('查询账单', [], model=model, context=context)
    # 工具里的意外异常回滚后作为 TOOL_FAILED 交给模型，不再让整张图停下；一直没有成功结果，节点最终失败。
    assert statuses(only(result)) == {'n1': 'failed'}
    assert any(item.get('result', {}).get('error') == 'TOOL_FAILED' for item in result['tool_calls'])
    stored = await latest_snapshot(context.db, 'u1', 'graph-session')
    assert stored['graphs'][0]['nodes'][0]['status'] == 'failed' and stored['graphs'][0]['outcome'] == 'failed'


@pytest.mark.asyncio
async def test_graph_rejects_tools_outside_the_current_node_domain(context, monkeypatch):
    executed = []

    async def execute(call, _context):
        executed.append(call['function']['name'])
        return {'data': {}}

    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '查看账单', domains=['bills']),
                 node('n2', '发起转账', kind='prepare', domains=['transfer'], depends_on=['n1']))
    model = GraphModel([plan], node_calls={'n1': [PlannedCall(
        name='manage_task_card', arguments={'action': 'create'})]})
    result = await nova_runtime.chat('看账单后转账', [], model=model, context=context)
    assert executed == []
    assert statuses(only(result)) == {'n1': 'failed', 'n2': 'failed'}
    assert 'n2' in model.node_prompts


@pytest.mark.asyncio
async def test_node_uses_each_tool_result_and_done_when_before_finishing(context, monkeypatch):
    executed = []

    async def execute(call, _context):
        name = call['function']['name']
        executed.append(name)
        return {'data': {'name': name}}

    class StepModel(GraphModel):
        async def generate_with_tools(self, **kwargs):
            count = self.native_counts.get('n1', 0)
            self.native_counts['n1'] = count + 1
            if count == 1:
                last_tool = next(item for item in reversed(kwargs['messages']) if item['role'] == 'tool')
                assert 'get_bill_analysis' in last_tool['content']
            if count < 2:
                name = ['get_bill_analysis', 'list_transactions'][count]
                return SimpleNamespace(data={'role': 'assistant', 'content': None,
                                             'tool_calls': [tool_message(f'call-{count}', name, {})]})
            assert '账单和流水均已查询' in next(item['content'] for item in kwargs['messages']
                                          if item['content'] and item['content'].startswith('当前节点：'))
            return SimpleNamespace(data=finish('finish'))

    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(task_graph.TaskNode(id='n1', goal='查询账单和流水', kind='query', domains=['bills'],
                                     done_when='账单和流水均已查询'))
    result = await nova_runtime.chat('查询账单和流水', [], model=StepModel([plan]), context=context)
    assert executed == ['get_bill_analysis', 'list_transactions']
    assert statuses(only(result)) == {'n1': 'done'}


@pytest.mark.asyncio
async def test_empty_contact_search_allows_transfer_draft_node(context, monkeypatch):
    executed = []
    live = {}

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        name = call['function']['name']
        executed.append(name)
        if name == 'search_contacts':
            return {'source': 'contacts.search', 'data': {'total': 0, 'items': []}}
        live['T1'] = {'type': 'execute', 'state': 'waiting_user'}
        return {'reply': '已创建待补充的转账草稿'}

    EmptySearchModel = GraphModel

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '核对周八联系人', domains=['contacts']),
                 node('n2', '创建周八转账草稿', kind='prepare', domains=['transfer'], depends_on=['n1']))
    model = EmptySearchModel([plan], node_calls={
        'n1': [PlannedCall(name='search_contacts', arguments={'query': '周八'})],
        'n2': [PlannedCall(name='manage_task_card',
                                      arguments={'action': 'create', 'recipient': '周八'})]})
    result = await nova_runtime.chat('给周八转钱', [], model=model,
                                     context=replace(context, original_message='给周八转钱'))
    assert executed == ['search_contacts', 'manage_task_card']
    assert statuses(only(result)) == {'n1': 'done', 'n2': 'waiting_user'}


@pytest.mark.asyncio
async def test_clarification_does_not_block_collection_draft_but_unfinished_card_does(context, monkeypatch):
    executed = []
    live = {}

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        executed.append(call['function']['name'])
        live['C1'] = {'type': 'collection', 'state': 'waiting_user'}
        return {'reply': '已创建待补充的收款草稿'}

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '询问收款对象', kind='clarify'),
                 node('n2', '创建待填写的收款草稿', kind='prepare', domains=['collection'],
                      depends_on=['n1']),
                 node('n4', '完成后说明结果', kind='answer', depends_on=['n2']))
    model = GraphModel([plan], node_calls={'n2': [PlannedCall(
        name='manage_task_card', arguments={'action': 'create', 'card_type': 'collection'})]})
    result = await nova_runtime.chat('向联系人发起收款', [], model=model,
                                     context=replace(context, original_message='向联系人发起收款'))
    assert executed == ['manage_task_card']
    assert statuses(only(result)) == {
        'n1': 'waiting_user', 'n2': 'waiting_user', 'n4': 'blocked'}
    assert 'n4' not in model.node_prompts


def test_only_an_unfinished_prepare_card_blocks_dependent_nodes():
    predecessor = {'id': 'n1', 'kind': 'clarify', 'status': 'waiting_user', 'level': 0,
                   'depends_on': []}
    dependent = {'id': 'n2', 'kind': 'prepare', 'status': 'planned', 'level': 1,
                 'depends_on': ['n1']}
    graph = {'nodes': [predecessor, dependent]}
    assert next(iter(graph_runner._ready_all(graph)), None) is dependent
    predecessor['kind'] = 'prepare'
    assert next(iter(graph_runner._ready_all(graph)), None) is None
    predecessor['status'] = 'done'
    assert next(iter(graph_runner._ready_all(graph)), None) is dependent


@pytest.mark.asyncio
async def test_node_cannot_complete_without_a_successful_tool_result(context):
    UnsupportedCompletion = GraphModel

    model = UnsupportedCompletion([draft(node('n1', '查询账单', domains=['bills']))])
    result = await nova_runtime.chat('查询账单', [], model=model, context=context)
    assert statuses(only(result)) == {'n1': 'failed'}
    assert not any(item.get('node_id') for item in result['tool_calls'])


@pytest.mark.asyncio
async def test_answer_node_runs_before_its_dependent_business_tool(context, monkeypatch):
    sequence = []
    live = {}

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        name = call['function']['name']
        sequence.append(name)
        if card_type(call) == 'calendar':
            live['C1'] = {'type': 'calendar', 'state': 'waiting_user'}
        return {'data': {'ok': True}}

    class OrderedModel(GraphModel):
        async def generate_text(self, **kwargs):
            sequence.append('answer')
            return SimpleNamespace(data='已核对账单并给出建议。')

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '查询账单', domains=['bills']),
                 node('n2', '分析账单', kind='answer', depends_on=['n1']),
                 node('n3', '记录日程', kind='prepare', domains=['calendar'], depends_on=['n2']))
    model = OrderedModel([plan], node_calls={
        'n1': [PlannedCall(name='get_bill_analysis', arguments={})],
        'n3': [PlannedCall(name='manage_task_card', arguments={
            'action': 'create', 'card_type': 'calendar', 'calendar': {'action': 'add'}})]})
    result = await nova_runtime.chat('分析账单后记日程', [], model=model, context=context)
    # 回答之后又生成了日程卡：最后补一段说明（第二个 answer），告诉用户这张卡在等确认。
    assert sequence == ['get_bill_analysis', 'answer', 'manage_task_card', 'answer']
    assert statuses(only(result)) == {'n1': 'done', 'n2': 'done', 'n3': 'waiting_user'}


@pytest.mark.asyncio
async def test_truncated_answer_fails_only_its_node_and_keeps_query_result(context, monkeypatch):
    budgets = []

    async def card_states(_context):
        return {}

    async def execute(call, _context):
        return {'data': {'ok': True}}

    class TruncatingModel(GraphModel):
        async def generate_text(self, **kwargs):
            budgets.append(kwargs['max_tokens'])
            raise LLMError('MODEL_OUTPUT_INCOMPLETE', finish_reason='length')

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '查询账单', domains=['bills']),
                 node('n2', '比较并分析', kind='answer', depends_on=['n1']))
    model = TruncatingModel([plan], node_calls={
        'n1': [PlannedCall(name='get_bill_analysis', arguments={})]})
    result = await nova_runtime.chat('分析账单', [], model=model, context=context)
    assert budgets == [graph_runner.MAX_REPLY_TOKENS]
    assert statuses(only(result)) == {'n1': 'done', 'n2': 'failed'}
    assert '超出本次生成上限' in result['reply']
    assert '状态暂时无法核对' not in result['reply']


@pytest.mark.asyncio
async def test_summary_reply_failure_does_not_report_graph_state_error(context, monkeypatch):
    async def card_states(_context):
        return {}

    async def execute(call, _context):
        return {'data': {'ok': True}}

    class UnavailableModel(GraphModel):
        async def generate_text(self, **kwargs):
            raise LLMError('MODEL_TIMEOUT')

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '查询账单', domains=['bills']), node('n2', '查询预算', domains=['bills']))
    model = UnavailableModel([plan], node_calls={
        'n1': [PlannedCall(name='get_bill_analysis', arguments={})],
        'n2': [PlannedCall(name='get_budget_status', arguments={})]})
    result = await nova_runtime.chat('查账单和预算', [], model=model, context=context)
    assert statuses(only(result)) == {'n1': 'done', 'n2': 'done'}
    # 总结回复失败时按节点状态兜底：说明原因，并如实列出各步骤已完成。
    assert '总结回复没能生成' in result['reply'] and '查询账单：已完成' in result['reply']
    assert '状态暂时无法核对' not in result['reply']


@pytest.mark.asyncio
async def test_graph_resumes_after_confirmation_without_replanning_or_replaying_done_nodes(context, monkeypatch):
    live = {}
    executed = []

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        name = call['function']['name']
        executed.append(name)
        if name == 'manage_task_card':
            live['T1'] = {'type': 'execute', 'state': 'waiting_user'}
        return {'data': {'task_opened': True}}

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    first_plan = draft(node('n1', '查询余额', domains=['accounts']),
                       node('n2', '准备转账', kind='prepare', domains=['transfer'], depends_on=['n1']),
                       node('n4', '完成后说明结果', kind='answer', depends_on=['n2']))
    first = GraphModel([first_plan], node_calls={
        'n1': [PlannedCall(name='get_financial_overview', arguments={})],
        'n2': [PlannedCall(name='manage_task_card', arguments={'action': 'create'})]})
    result = await nova_runtime.chat('查余额后给对方转账', [], model=first, context=context)
    assert executed == ['get_financial_overview', 'manage_task_card']
    assert statuses(only(result))['n2'] == 'waiting_user' and statuses(only(result))['n4'] == 'blocked'
    await record_turn(context, 'r1')

    live['T1'] = {'type': 'execute', 'state': 'done'}
    followup = GraphModel([delta(continue_graphs=[only(result)['graph_id']])])
    second = await nova_runtime.chat('我已经确认', [], model=followup,
                                     context=replace(context, request_id='r2', original_message='我已经确认'))
    assert executed == ['get_financial_overview', 'manage_task_card']
    assert statuses(only(second)) == {key: 'done' for key in ('n1', 'n2', 'n4')}
    assert only(second)['version'] == 1


@pytest.mark.asyncio
async def test_answering_a_query_clarification_resumes_original_prepare_node(context, monkeypatch):
    live = {}
    executed = []

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        name = call['function']['name']
        executed.append(name)
        if name == 'manage_task_card':
            live['T1'] = {'type': 'execute', 'state': 'waiting_user'}
        return {'data': {'ok': True}}

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    original = draft(node('n1', '确定金额基数', domains=['accounts']),
                     node('n2', '核对联系人', domains=['contacts']),
                     node('n3', '创建转账任务卡', kind='prepare', domains=['transfer'], depends_on=['n1', 'n2']))
    stored = _planned(original)
    stored.update(graph_id='TG-original', version=1, outcome='waiting_user', execution_mode='bound')
    stored['nodes'][0]['status'] = 'waiting_user'
    stored['nodes'][1]['status'] = 'done'
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'previous-request', stored)
    await record_turn(context, 'previous-request')

    model = GraphModel([delta(continue_graphs=['TG-original'])], node_calls={
        'n1': [PlannedCall(name='get_financial_overview', arguments={})],
        'n3': [PlannedCall(name='manage_task_card', arguments={'action': 'create'})]})
    result = await nova_runtime.chat('18465.18', [], model=model, context=context)
    assert '"graph_id": "TG-original"' in model.graph_prompts[0]
    assert only(result)['graph_id'] == 'TG-original' and only(result)['version'] == 1
    assert executed == ['get_financial_overview', 'manage_task_card']
    assert statuses(only(result)) == {'n1': 'done', 'n2': 'done', 'n3': 'waiting_user'}


@pytest.mark.asyncio
async def test_one_turn_continues_one_graph_and_creates_another_in_the_same_space(context, monkeypatch):
    executed = []

    async def execute(call, _context):
        executed.append(call['function']['name'])
        return {'data': {'ok': True}}

    monkeypatch.setattr(nova, 'execute_tool', execute)
    for graph_id, domain, request_id in [('TG-bills', 'bills', 'old-bills'),
                                         ('TG-accounts', 'accounts', 'old-accounts')]:
        stored = _planned(draft(node('n1', '查询事实', domains=[domain])))
        stored.update(graph_id=graph_id, version=1, outcome='waiting_user', execution_mode='bound')
        stored['nodes'][0]['status'] = 'waiting_user'
        await nova_task_graphs.save(context.db, 'u1', 'graph-session', request_id, stored)
        await record_turn(context, request_id)

    turn = draft(node('n1', '给出新建议', kind='answer'), continue_graphs=['TG-bills'])
    model = GraphModel([turn], node_calls={'n1': [PlannedCall(name='get_bill_analysis', arguments={})]})
    result = await nova_runtime.chat('继续查账单，另外给个建议', [], model=model, context=context)
    candidates = json.loads(model.graph_prompts[0].split('最近的在前）：', 1)[1])
    assert {'TG-bills', 'TG-accounts'} <= {item['graph_id'] for item in candidates}
    touched = [graph['graph_id'] for graph in result['task_graphs']]
    assert touched[0] == 'TG-bills' and touched[1] not in {'TG-bills', 'TG-accounts'} and len(touched) == 2
    assert executed == ['get_bill_analysis']
    assert all(node['changed'] for graph in result['task_graphs'] for node in graph['nodes'])
    await record_turn(context, 'r1')

    space = await nova_task_graphs.space(context.db, 'u1', 'graph-session')
    assert [graph['graph_id'] for graph in space['graphs']] == ['TG-bills', 'TG-accounts', touched[1]]
    assert statuses(task_graph.graph_of(space, 'TG-accounts')) == {'n1': 'waiting_user'}
    history = await nova_task_graphs.graphs(context.db, 'u1', 'graph-session')
    assert [graph['graph_id'] for graph in history if graph['request_id'] == 'r1'] == touched

    replay = await nova_runtime.chat('继续查账单', [], model=GraphModel([]), context=context)
    assert [graph['graph_id'] for graph in replay['task_graphs']] == touched and executed == ['get_bill_analysis']


@pytest.mark.asyncio
async def test_reopened_node_runs_again_without_touching_other_graphs(context, monkeypatch):
    executed = []

    async def execute(call, _context):
        executed.append(call['function']['name'])
        return {'data': {'ok': True}}

    monkeypatch.setattr(nova, 'execute_tool', execute)
    space = bound_space(
        {"graph_id": "TG-a", "nodes": [stored_node("n1", "查询账单", domains=["bills"], status="waiting_user")]},
        {"graph_id": "TG-b", "nodes": [stored_node("n1", "查询账户", domains=["accounts"], status="waiting_user")]})
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'old', space)
    await record_turn(context, 'old')
    model = GraphModel([delta(node_updates=[task_graph.NodeUpdate(graph_id='TG-a', node_id='n1', action='reopen')])],
                       calls=[PlannedCall(name='get_bill_analysis', arguments={})])
    result = await nova_runtime.chat('账单查本月的', [], model=model, context=context)
    assert executed == ['get_bill_analysis']
    assert [graph['graph_id'] for graph in result['task_graphs']] == ['TG-a']
    assert only(result)['version'] == 2 and statuses(only(result)) == {'n1': 'done'}
    saved = await latest_snapshot(context.db, 'u1', 'graph-session')
    assert statuses(task_graph.graph_of(saved, 'TG-b')) == {'n1': 'waiting_user'}


@pytest.mark.asyncio
async def test_resumed_node_receives_private_prior_tool_results(context):
    stored = _planned(draft(node('n1', '查询余额', domains=['accounts']),
                            node('n2', '解释余额', kind='answer', depends_on=['n1'])))
    stored.update(graph_id='TG-evidence', version=1, outcome='planned', execution_mode='bound',
                  node_results=[{'node_id': 'n1', 'name': 'get_financial_overview',
                                 'arguments': '{}', 'result': {'data': {'available_fen': 12345}}}])
    stored['nodes'][0]['status'] = 'done'
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'previous-request', stored)
    await record_turn(context, 'previous-request')

    class EvidenceModel(GraphModel):
        async def generate_text(self, **kwargs):
            assert any('"available_fen": 12345' in (item.get('content') or '') for item in kwargs['messages'])
            return SimpleNamespace(data='可用资金已查明。')

    model = EvidenceModel([delta(continue_graphs=['TG-evidence'])])
    result = await nova_runtime.chat('继续说明', [], model=model, context=context)
    assert only(result)['nodes'][1]['status'] == 'done'
    assert 'node_results' not in only(result)
    saved = await latest_snapshot(context.db, 'u1', 'graph-session')
    assert task_graph.graph_of(saved, 'TG-evidence')['node_results'] == stored['node_results']


@pytest.mark.asyncio
async def test_changed_goal_revises_only_unexecuted_nodes(context):
    stored = _planned(draft(node('n1', '查询账单', domains=['bills']),
                            node('n2', '说明旧目标', kind='answer', depends_on=['n1'])))
    stored.update(graph_id='TG-revise', version=1, outcome='planned', execution_mode='bound')
    stored['nodes'][0]['status'] = 'done'
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'previous-request', stored)
    await record_turn(context, 'previous-request')

    changed = delta(node_updates=[task_graph.NodeUpdate(graph_id='TG-revise', node_id='n2', action='revise',
                                                        goal='说明新的目标')])
    model = GraphModel([changed])
    result = await nova_runtime.chat('请改成说明新的目标', [], model=model, context=context)
    graph = only(result)
    assert graph['graph_id'] == 'TG-revise' and graph['version'] == 2
    assert statuses(graph) == {'n1': 'done', 'n2': 'done'}
    assert graph['nodes'][1]['goal'] == '说明新的目标'
    assert len(model.graph_prompts) == 1 and 'n1' not in model.node_prompts


@pytest.mark.asyncio
async def test_update_rejects_graph_id_outside_the_space():
    candidate = _planned(draft(node('n1', '查账单', domains=['bills'])))
    candidate.update(graph_id='TG-owned', version=1, execution_mode='bound')
    candidate['nodes'][0]['status'] = 'waiting_user'
    invalid = delta(continue_graphs=['TG-other'])
    model = GraphModel([invalid, invalid])
    assert await task_graph.update(model, [{'role': 'user', 'content': '继续'}], CATALOG,
                                   bound_space(candidate), 'r2') == (None, None, False)
    assert len(model.graph_prompts) == 2 and 'TG-other' in model.graph_prompts[1]


@pytest.mark.asyncio
async def test_ambiguous_active_graphs_ask_which_task_to_continue(context):
    for graph_id, request_id in [('TG-a', 'old-a'), ('TG-b', 'old-b')]:
        stored = _planned(draft(node('n1', '查询事实', domains=['bills'])))
        stored.update(graph_id=graph_id, version=1, outcome='waiting_user', execution_mode='bound')
        stored['nodes'][0]['status'] = 'waiting_user'
        await nova_task_graphs.save(context.db, 'u1', 'graph-session', request_id, stored)
        await record_turn(context, request_id)
    model = GraphModel([delta(clarification='请问要继续哪一项账单查询？')])
    result = await nova_runtime.chat('继续', [], model=model, context=context)
    assert result['reply'] == '请问要继续哪一项账单查询？'
    assert 'task_graphs' not in result


def test_prepare_status_follows_its_cards_and_view_cards_finish_on_creation():
    waiting = {**stored_node('n1', '准备转账', kind='prepare', domains=['transfer'], status='waiting_user'),
               'task_ids': ['T1']}
    assert graph_runner._prepare_status(waiting, {'T1': {'state': 'waiting_user'}}) == 'waiting_user'
    assert graph_runner._prepare_status(waiting, {'T1': {'state': 'done'}}) == 'done'
    assert graph_runner._prepare_status(waiting, {'T1': {'state': 'cancelled'}}) == 'cancelled'
    view_only = {**stored_node('n1', '打开收益卡', kind='prepare', domains=['wealth'], status='planned'),
                 'view_ids': ['W1']}
    assert graph_runner._prepare_status(view_only, {}) == 'done'
    assert task_graph.dependency_satisfied({**view_only, 'status': 'done'})
    assert not task_graph.dependency_satisfied({**waiting, 'status': 'waiting_user'})


@pytest.mark.asyncio
async def test_view_only_card_finishes_its_prepare_node_without_blocking_dependents(context, monkeypatch):
    """收益卡这类只读展示卡不进入任务卡状态：按工具返回的卡片 ID 记下，生成即完成，后续节点照常运行。"""
    sequence = []

    async def card_states(_context):
        return {}

    async def execute(call, _context):
        sequence.append(card_type(call))
        return {'card_id': 'W1', 'reply': '已打开理财收益卡'}

    class AnsweringModel(GraphModel):
        async def generate_text(self, **kwargs):
            sequence.append('answer')
            return SimpleNamespace(data='收益情况如卡片所示。')

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '打开理财收益卡', kind='prepare', domains=['wealth']),
                 node('n2', '说明收益情况', kind='answer', depends_on=['n1']))
    model = AnsweringModel([plan], node_calls={'n1': [PlannedCall(
        name='manage_task_card', arguments={'action': 'create', 'card_type': 'wealth_returns'})]})
    result = await nova_runtime.chat('打开我的收益卡并说明一下', [], model=model, context=context)
    assert sequence == ['wealth_returns', 'answer']
    graph = only(result)
    assert statuses(graph) == {'n1': 'done', 'n2': 'done'}
    stored = (await nova_task_graphs.graphs(context.db, 'u1', 'graph-session'))[0]
    assert stored['nodes'][0]['view_ids'] == ['W1'] and not stored['nodes'][0].get('task_ids')


@pytest.mark.asyncio
async def test_prepare_node_gets_only_its_domain_card_schema_and_cannot_write_other_cards(context, monkeypatch):
    """转账节点只拿到转账卡的定义；写其他业务的卡会被服务端拒绝，不会执行。"""
    executed, enums = [], []

    async def card_states(_context):
        return {}

    async def execute(call, _context):
        executed.append(card_type(call))
        return {'data': {'ok': True}}

    class SchemaModel(GraphModel):
        async def generate_with_tools(self, **kwargs):
            card = next(item for item in kwargs['tools'] if item['function']['name'] == 'manage_task_card')
            enums.append(card['function']['parameters']['properties']['card_type']['enum'])
            return await super().generate_with_tools(**kwargs)

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    model = SchemaModel([draft(node('n1', '准备给李四的转账', kind='prepare', domains=['transfer']))], node_calls={
        'n1': [PlannedCall(name='manage_task_card', arguments={'action': 'create', 'card_type': 'calendar'})]})
    result = await nova_runtime.chat('给李四转账', [], model=model, context=context)
    assert enums and all(enum == ['transfer'] for enum in enums)
    assert executed == []
    assert statuses(only(result)) == {'n1': 'failed'}
    rejected = [item for item in result['tool_calls'] if item.get('node_id') == 'n1' and item['name'] == 'manage_task_card']
    assert rejected and rejected[0]['result']['error'] == 'CARD_TYPE_NOT_IN_NODE'


@pytest.mark.asyncio
async def test_prepare_finish_is_refused_when_only_other_tasks_have_cards(context, monkeypatch):
    """A card that belongs to another task never lets this node finish."""
    live = {'OTHER': {'type': 'execute', 'state': 'waiting_user'}}
    verdicts = []

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        return {'data': {'ok': True}}

    class FinishingModel(GraphModel):
        async def generate_with_tools(self, **kwargs):
            verdicts.extend(json.loads(item['content']) for item in kwargs['messages']
                            if item['role'] == 'tool' and item['tool_call_id'].endswith('finish'))
            return await super().generate_with_tools(**kwargs)

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    model = FinishingModel([draft(node('n1', '为每位联系人准备转账', kind='prepare', domains=['transfer']))],
                           calls=[PlannedCall(name='manage_task_card', arguments={'action': 'create'})])
    result = await nova_runtime.chat('给所有联系人转账', [], model=model, context=context)
    assert statuses(only(result)) == {'n1': 'failed'}
    assert only(result)['nodes'][0].get('task_ids', []) == []
    assert verdicts and verdicts[0]['accepted'] is False and '任务卡' in verdicts[0]['reason']


@pytest.mark.asyncio
async def test_prepare_node_creates_every_draft_in_one_step_of_the_shared_conversation(context, monkeypatch):
    """Drafts missing an amount are filled on the card; all three go out in one model step."""
    live, created, steps = {}, [], []

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        recipient = json.loads(call['function']['arguments']).get('recipient')
        if recipient:
            created.append(recipient)
            live['T-' + recipient] = {'type': 'execute', 'state': 'waiting_user'}
            return {'reply': '第1笔转账请补充或选择：转账金额'}
        return {'data': {'total': 3, 'items': [{'name': name} for name in ('李四', '王五', '赵六')]}}

    class DraftModel(GraphModel):
        async def generate_with_tools(self, **kwargs):
            node_id = current_node(kwargs['messages'])
            steps.append(node_id)
            count = self.native_counts.get(node_id, 0)
            self.native_counts[node_id] = count + 1
            if count:
                return SimpleNamespace(data=finish(f'{node_id}-finish'))
            if node_id == 'n1':
                calls = [tool_message('contacts', 'list_contacts', {})]
            else:
                # n2 sees n1's contact list as a native tool result in the same conversation.
                assert any(item['role'] == 'tool' and '赵六' in item['content'] for item in kwargs['messages'])
                calls = [tool_message(f'draft-{name}', 'manage_task_card', {'action': 'create', 'recipient': name})
                         for name in ('李四', '王五', '赵六')]
            return SimpleNamespace(data={'role': 'assistant', 'content': None, 'tool_calls': calls})

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '查询全部联系人', domains=['contacts']),
                 node('n2', '为每位联系人生成空白转账草稿', kind='prepare', domains=['transfer'], depends_on=['n1']))
    result = await nova_runtime.chat('向我所有联系人转账', [], model=DraftModel([plan]), context=context)
    assert created == ['李四', '王五', '赵六']
    assert steps == ['n1', 'n1', 'n2', 'n2']
    graph = only(result)
    assert statuses(graph) == {'n1': 'done', 'n2': 'waiting_user'}
    assert len(graph['nodes'][1]['task_ids']) == 3


@pytest.mark.asyncio
async def test_prepare_node_that_answers_in_text_must_call_a_tool_next(context, monkeypatch):
    live, choices = {}, []

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        live['T1'] = {'type': 'execute', 'state': 'waiting_user'}
        return {'reply': '第1笔转账请补充或选择：转账金额'}

    class TalkativeModel(GraphModel):
        async def generate_with_tools(self, **kwargs):
            choices.append(kwargs['tool_choice'])
            if len(choices) == 1:
                return SimpleNamespace(data={'role': 'assistant', 'content': '请先告诉我金额。'})
            if len(choices) == 2:
                return SimpleNamespace(data={'role': 'assistant', 'content': None, 'tool_calls': [
                    tool_message('forced', 'manage_task_card', {'action': 'create', 'recipient': '李四'})]})
            return SimpleNamespace(data=finish('done-finish'))

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '生成空白转账草稿', kind='prepare', domains=['transfer']))
    result = await nova_runtime.chat('给李四转账', [], model=TalkativeModel([plan]), context=context)
    assert choices == ['auto', 'required', 'auto']
    assert statuses(only(result)) == {'n1': 'waiting_user'}
    assert '请先告诉我金额' not in result['reply']


@pytest.mark.asyncio
async def test_ready_query_nodes_run_concurrently_and_join_the_conversation(context, monkeypatch):
    import asyncio
    started, both_started = [], asyncio.Event()

    async def execute(call, _context):
        name = call['function']['name']
        started.append(name)
        if len(started) == 2:
            both_started.set()
        # Each query waits until the other has started, so this only finishes if they overlap.
        await asyncio.wait_for(both_started.wait(), timeout=2)
        return {'data': {'name': name}}

    seen = []

    class AnswerModel(GraphModel):
        async def generate_text(self, **kwargs):
            seen.append(' '.join(item['content'] for item in kwargs['messages'] if item.get('content')))
            return SimpleNamespace(data='已综合两项结果。')

    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '汇总本月支出', domains=['bills']),
                 node('n2', '查看现有预算', domains=['bills']),
                 node('n3', '给出预算建议', kind='answer', depends_on=['n1', 'n2']))
    model = AnswerModel([plan], node_calls={
        'n1': [PlannedCall(name='get_bill_analysis', arguments={})],
        'n2': [PlannedCall(name='get_budget_status', arguments={})]})
    result = await nova_runtime.chat('看支出和预算后给建议', [], model=model, context=context)
    assert sorted(started) == ['get_bill_analysis', 'get_budget_status']
    assert statuses(only(result)) == {'n1': 'done', 'n2': 'done', 'n3': 'done'}
    # The answer node reads both branch results from the shared conversation.
    assert 'get_bill_analysis' in seen[0] and 'get_budget_status' in seen[0]


async def _edit_existing_collection(context, monkeypatch, result_for_update):
    """An earlier graph made card C1; a new prepare node edits it in place via target_card_id."""
    live = {'C1': {'type': 'collection', 'state': 'waiting_user', 'digest': 'per-person'}}
    space = bound_space({"graph_id": "TG-old", "nodes": [
        {**stored_node("n1", "生成收款草稿", kind="prepare", domains=["collection"], status="waiting_user"),
         "task_ids": ["C1"]}]})
    await nova_task_graphs.save(context.db, 'u1', 'graph-session', 'old', space)
    await record_turn(context, 'old')

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        return result_for_update(live)

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    # 改卡节点不依赖生成这张卡的原节点：原节点要等本人办完卡才放行。
    turn = draft(node('n3', '把收款草稿改为 AA 均分', kind='prepare', domains=['collection']), graph='TG-old')
    model = GraphModel([turn], node_calls={'n3': [PlannedCall(
        name='manage_task_card',
        arguments={'action': 'update', 'card_type': 'collection', 'card_id': 'C1',
                   'collection': {'set': {'split_equally': True}}})]})
    return await nova_runtime.chat('都勾选上AA', [], model=model, context=context), model


@pytest.mark.asyncio
async def test_editing_an_existing_card_links_it_to_the_editing_node(context, monkeypatch):
    def switch_to_aa(live):
        # The card stays a draft waiting for the user; only its content changes.
        live['C1'] = {'type': 'collection', 'state': 'waiting_user', 'digest': 'aa'}
        return {'reply': '已更新这张收款草稿：改为AA均分。'}

    result, model = await _edit_existing_collection(context, monkeypatch, switch_to_aa)
    graph = only(result)
    assert statuses(graph)['n3'] == 'waiting_user'
    assert graph['nodes'][1]['task_ids'] == ['C1']
    assert model.native_counts['n3'] == 2  # one edit, one accepted finish: no retries


@pytest.mark.asyncio
async def test_card_already_in_the_requested_state_lets_the_node_finish(context, monkeypatch):
    def already_aa(_live):
        return {'error': 'COLLECTION_NO_CHANGE', 'message': '没有识别到需要修改的内容，这张收款草稿保持不变。'}

    result, _ = await _edit_existing_collection(context, monkeypatch, already_aa)
    assert statuses(only(result))['n3'] == 'waiting_user'
    assert only(result)['nodes'][1]['task_ids'] == ['C1']


def test_card_states_carry_a_content_digest_hidden_from_public_views():
    first = task_graph_status._card_state({'id': 'C1', 'type': 'collection', 'status': 'DRAFT', 'completed': False,
                                           'description': {'split_equally': False}})
    second = task_graph_status._card_state({'id': 'C1', 'type': 'collection', 'status': 'DRAFT', 'completed': False,
                                            'description': {'split_equally': True}})
    assert first['state'] == second['state'] == 'waiting_user' and first['digest'] != second['digest']
    assert task_graph_status.public_states({'C1': first}) == {'C1': {'type': 'collection', 'state': 'waiting_user'}}


@pytest.mark.asyncio
async def test_repeated_invalid_operation_is_dropped_while_valid_ones_still_apply():
    space = bound_space({"graph_id": "TG-old", "nodes": [
        {**stored_node("n1", "生成收款草稿", kind="prepare", domains=["collection"], status="waiting_user"),
         "task_ids": ["C1"]}]})
    catalog = {"businesses": [{"domain": "collection", "name": "收款"}]}
    mixed = draft(node("n3", "撤销收款草稿", kind="prepare", domains=["collection"]), graph="TG-old",
                  node_updates=[task_graph.NodeUpdate(graph_id="TG-old", node_id="n1", action="cancel")])
    model = GraphModel([mixed, mixed])
    updated, clarification, _ = await task_graph.update(model, [], catalog, space, "r2")
    assert clarification is None and '跟随卡片的实时状态' in model.graph_prompts[1]
    graph = task_graph.graph_of(updated, "TG-old")
    assert statuses(graph) == {"n1": "waiting_user", "n3": "planned"}
    assert len(updated['dropped']) == 1 and 'n1' in updated['dropped'][0]

    only_invalid = delta(node_updates=[task_graph.NodeUpdate(graph_id="TG-old", node_id="n1", action="cancel")])
    assert await task_graph.update(GraphModel([only_invalid, only_invalid]), [], catalog, space, "r3") == (None, None, False)


def test_streamed_snapshot_keeps_linked_nodes_instead_of_reading_them_as_cancelled():
    graph = {'graph_id': 'TG-stream', 'execution_mode': 'bound', 'outcome': 'planned', 'nodes': [
        {'id': 'n1', 'kind': 'prepare', 'domains': ['wealth'], 'depends_on': [], 'status': 'waiting_user',
         'task_ids': ['NW1']},
        {'id': 'n3', 'kind': 'answer', 'domains': [], 'depends_on': ['n1'], 'status': 'planned'}]}
    streamed = {node['id']: node['status'] for node in task_graph_status.derive(graph, None)['nodes']}
    assert streamed == {'n1': 'waiting_user', 'n3': 'blocked'}
    # With real card states the card decides; an unread card is still treated as gone.
    live = {node['id']: node['status'] for node in
            task_graph_status.derive(graph, {'NW1': {'state': 'waiting_user'}})['nodes']}
    assert live['n1'] == 'waiting_user'
    assert {node['id']: node['status'] for node in task_graph_status.derive(graph, {})['nodes']}['n1'] == 'cancelled'


# ---------------------------------------------------------------------------
# 本人在任务卡上完成操作后，任务图在没有新用户消息的情况下继续执行。

TRANSFER_THEN_BALANCE = draft(
    node('n1', '准备给李四的转账', kind='prepare', domains=['transfer']),
    node('n3', '查询转账后的余额', domains=['accounts'], depends_on=['n1']),
    node('n4', '分析当前余额', kind='answer', depends_on=['n3']))


async def _waiting_transfer_graph(context, monkeypatch):
    """First turn: the transfer card is prepared and the graph waits for the user's confirmation."""
    from backend.app.services.ai import llm as llm_package
    (await context.db.get(NovaConversationORM, 'graph-session')).title_ciphertext = _encrypt('test')
    live, executed = {}, []

    async def card_states(_context):
        return dict(live)

    async def execute(call, _context):
        name = call['function']['name']
        executed.append(name)
        if name == 'manage_task_card':
            live['T1'] = {'type': 'execute', 'state': 'waiting_user'}
        return {'data': {'task_opened': True}}

    monkeypatch.setattr(task_graph_status, 'card_states', card_states)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    monkeypatch.setattr(llm_package, 'get_mode', lambda: 'model')
    first = GraphModel([TRANSFER_THEN_BALANCE], node_calls={
        'n1': [PlannedCall(name='manage_task_card', arguments={'action': 'create'})]})
    result = await nova_runtime.chat('先给李四转账，再分析我现在的余额', [], model=first, context=context)
    assert executed == ['manage_task_card']
    assert statuses(only(result))['n1'] == 'waiting_user' and statuses(only(result))['n3'] == 'blocked'
    await record_turn(context, 'r1')
    return live, executed


def _continuation_model():
    # 续接不调用规划器：graphs 为空，一旦请求任务空间更新就会失败。
    return GraphModel([], node_calls={
        'n3': [PlannedCall(name='get_financial_overview', arguments={})]})


async def _history(context):
    from backend.app.services.bank import nova_conversations
    return (await nova_conversations.get(context.db, 'u1', 'graph-session'))['messages']


@pytest.mark.asyncio
async def test_confirmed_card_continues_remaining_nodes_without_a_user_message(context, monkeypatch):
    from backend.app.services.ai import task_graph_resume
    from backend.app.services.bank import nova_conversations
    live, executed = await _waiting_transfer_graph(context, monkeypatch)

    live['T1'] = {'type': 'execute', 'state': 'done'}
    continuation = await task_graph_resume.prepare(context, await _history(context))
    assert continuation is not None
    assert continuation.context.request_id.startswith('resume-')
    assert '已记录的请求' in continuation.messages[1]['content']
    # 刚完成的卡片以实时结果交给模型，不只依赖上一轮“待补充”的回复。
    status = json.loads(continuation.messages[1]['content'])['system_status']
    assert [card['id'] for card in status['finished_cards']] == ['T1']
    assert status['finished_cards'][0]['state'] == 'done'
    assert 'finished_cards' in continuation.messages[2]['content']

    # 同一次卡片变化在执行期间再次触发，不会被重复认领。
    assert await task_graph_resume.prepare(context, await _history(context)) is None

    result = await task_graph_resume.execute(continuation, model=_continuation_model())
    assert executed == ['manage_task_card', 'get_financial_overview']
    assert statuses(only(result)) == {key: 'done' for key in ('n1', 'n3', 'n4')}
    assert only(result)['request_id'] == continuation.context.request_id
    assert result['reply']

    await nova_conversations.append_reply(context.db, 'u1', 'graph-session',
                                          continuation.context.request_id, result['reply'])
    space = await nova_task_graphs.space(context.db, 'u1', 'graph-session')
    assert all(node['status'] == 'done' for node in space['graphs'][0]['nodes'])
    # 已续接完成后，再次触发不会重复执行。
    assert await task_graph_resume.prepare(context, await _history(context)) is None


@pytest.mark.asyncio
async def test_interrupted_continuation_preserves_completed_nodes_after_lease_expires(context, monkeypatch):
    from backend.app.models.nova_task_graph import NovaTaskGraphORM
    from backend.app.services.ai import task_graph_resume

    live, executed = await _waiting_transfer_graph(context, monkeypatch)
    live['T1'] = {'type': 'execute', 'state': 'done'}
    first = await task_graph_resume.prepare(context, await _history(context))
    assert first is not None
    result = await task_graph_resume.execute(first, model=_continuation_model())
    assert statuses(only(result)) == {key: 'done' for key in ('n1', 'n3', 'n4')}

    # The worker checkpoint was committed but the conversation reply was never written.
    request_id = first.context.request_id
    owner, session = first.context.user_id, first.context.session_id
    row = await context.db.get(NovaTaskGraphORM, nova_task_graphs._row_key(owner, session, request_id))
    row.created_at = datetime.now(timezone.utc) - timedelta(seconds=nova_task_graphs.CLAIM_STALE_SECONDS + 1)
    await context.db.commit()
    resumed = await task_graph_resume.prepare(context, await _history(context))
    assert resumed is not None and resumed.context.request_id == request_id
    recovered = await task_graph_resume.execute(resumed, model=GraphModel([]))
    assert statuses(only(recovered)) == {key: 'done' for key in ('n1', 'n3', 'n4')}
    assert executed == ['manage_task_card', 'get_financial_overview']
    assert recovered['reply']


@pytest.mark.asyncio
async def test_cancelled_confirmation_continues_once_to_explain_without_running_dependents(context, monkeypatch):
    from backend.app.services.ai import task_graph_resume
    live, executed = await _waiting_transfer_graph(context, monkeypatch)

    live['T1'] = {'type': 'execute', 'state': 'cancelled'}
    continuation = await task_graph_resume.prepare(context, await _history(context))
    assert continuation is not None
    result = await task_graph_resume.execute(continuation, model=_continuation_model())
    assert executed == ['manage_task_card']
    graph = statuses(only(result))
    assert graph['n1'] == 'cancelled' and graph['n3'] == 'skipped' and graph['n4'] in {'skipped', 'blocked'}
    assert result['reply']


@pytest.mark.asyncio
async def test_card_activity_without_a_finished_card_does_not_continue(context, monkeypatch):
    from backend.app.services.ai import task_graph_resume
    await _waiting_transfer_graph(context, monkeypatch)
    # 卡片仍待确认（例如只是改了表单），不触发续接，也不调用模型。
    assert await task_graph_resume.prepare(context, await _history(context)) is None


def test_continuation_request_id_is_stable_per_card_transition():
    from backend.app.services.ai import task_graph_resume
    space = bound_space({'graph_id': 'TG-a', 'request_id': 'r1', 'nodes': [
        {**stored_node('n1', '准备转账', kind='prepare', domains=['transfer'], status='waiting_user'),
         'task_ids': ['T1']},
        stored_node('n3', '查余额', domains=['accounts'], depends_on=['n1'], status='planned')]})
    done = {'T1': {'type': 'execute', 'state': 'done'}}
    synced, touched, marks = task_graph_resume.plan(space, done)
    assert touched == ['TG-a'] and marks == ['TG-a/n1:done']
    assert synced['baseline']['TG-a/n1'] == 'waiting_user'
    assert (task_graph_resume.request_id_for('u1', 's', marks)
            == task_graph_resume.request_id_for('u1', 's', task_graph_resume.plan(space, done)[2]))
    assert task_graph_resume.plan(space, {'T1': {'type': 'execute', 'state': 'waiting_user'}})[1] == []


@pytest.mark.asyncio
async def test_node_sees_live_results_of_cards_linked_to_its_prerequisites(monkeypatch):
    from backend.app.services.ai import graph_runner
    seen = []

    async def fake_results(_context, ids):
        seen.append(ids)
        return [{'id': card, 'state': 'done', 'status': 'SUCCEEDED'} for card in ids]

    monkeypatch.setattr(graph_runner, 'card_results', fake_results)
    graph = {'graph_id': 'G', 'nodes': [
        {'id': 'n1', 'kind': 'prepare', 'depends_on': [], 'task_ids': ['T1']},
        {'id': 'n3', 'kind': 'answer', 'depends_on': ['n1'], 'task_ids': []}]}
    message = await graph_runner._related_cards_message(None, graph, graph['nodes'][1])
    assert seen == [['T1']] and 'SUCCEEDED' in message['content'] and '以此为准' in message['content']
    assert await graph_runner._related_cards_message(None, graph, graph['nodes'][0]) is None



@pytest.mark.asyncio
async def test_summary_and_answer_stream_after_sentence_validation(context, monkeypatch):
    async def execute(call, _context):
        return {"data": {"total_fen": 120000}}

    monkeypatch.setattr(nova, "execute_tool", execute)

    class StreamingModel(GraphModel):
        async def generate_text(self, **kwargs):
            pieces = ['本月支出', '1200元。']
            if kwargs.get('on_delta') is not None:
                for piece in pieces:
                    await kwargs['on_delta'](piece)
            return SimpleNamespace(data=''.join(pieces))

    async def run(plan, request_id):
        events = []

        async def on_event(event):
            events.append(event)

        model = StreamingModel([plan], node_calls={'n1': [PlannedCall(name='get_bill_analysis', arguments={})],
                                                   'n2': [PlannedCall(name='get_budget_status', arguments={})]})
        result = await nova_runtime.chat('看本月支出', [], model=model,
                                         context=replace(context, request_id=request_id), on_event=on_event)
        await nova._stream_reply(on_event, result)  # what nova.chat does after the runtime
        return result, [event for event in events if event['type'] in {'delta', 'reset'}]

    # Both the final summary and an answer node stream the checked sentence once.
    result, events = await run(draft(node('n1', '汇总本月支出', domains=['bills']),
                                     node('n2', '查看现有预算', domains=['bills'])), 'r-stream-1')
    assert result['reply'] == '本月支出1200元。' and '_streamed' not in result
    assert events == [{'type': 'delta', 'text': '本月支出1200元。'}]

    result, events = await run(draft(node('n1', '汇总本月支出', domains=['bills']),
                                     node('n2', '说明支出', kind='answer', depends_on=['n1'])), 'r-stream-2')
    assert result['reply'] == '本月支出1200元。'
    assert events == [{'type': 'delta', 'text': '本月支出1200元。'}]


def test_model_sees_the_card_view_not_the_frontend_card_payload():
    """理财卡等工具结果带着给前端用的整组卡片数据（单张十几万字）；模型只看统一卡片视图 card，
    否则截断后只剩前端数据、看不到 card，多轮累积还会超出上下文上限。"""
    huge = [{'task_id': 'W1', 'form': {'candidate_groups': ['x' * 50000] * 4}}]
    value = {'reply': '已更新', 'wealth_cards': huge, 'card_id': 'W1', 'card': {'card_id': 'W1', 'step': 'selected'}}
    content = graph_runner._tool_content(value)
    assert '"card": {"card_id": "W1"' in content and 'candidate_groups' not in content
    assert len(content) < 1000 and value['wealth_cards'] is huge  # 原结果不被修改
    # 没有统一卡片视图的结果照旧（只按长度截断，外加转义包裹）
    plain = graph_runner._tool_content({'wealth_cards': huge})
    assert 'candidate_groups' in plain and len(plain) <= graph_runner.MAX_TOOL_CONTENT + 200


def test_prior_results_keep_only_the_latest_state_of_each_card():
    """连续多轮改同一张卡时，先前节点结果里同一张卡只保留最新一次；查询结果和其他卡的结果都保留。"""
    def card(node_id, card_id, version):
        return {'node_id': node_id, 'name': 'manage_task_card',
                'result': {'card_id': card_id, 'card': {'card_id': card_id, 'version': version}}}
    query = {'node_id': 'n1', 'name': 'list_cards', 'result': {'data': {'items': []}}}
    items = [query, card('n2', 'C1', 1), card('n3', 'C1', 2), card('n3', 'C2', 1), card('n4', 'C1', 3)]
    kept = graph_runner._latest_card_results(items)
    assert [(item['node_id'], (item['result'].get('card') or {}).get('version')) for item in kept] == \
        [('n1', None), ('n3', 1), ('n4', 3)]
    assert len(items) == 5  # 任务空间保存的结果不变


@pytest.mark.asyncio
async def test_task_space_stores_compact_results_but_the_reply_keeps_frontend_cards(context, monkeypatch):
    """任务空间的节点结果不重复保存前端整组卡片数据；本轮回复（给前端）仍带着完整结果。"""
    huge = [{'task_id': 'W1', 'form': {'candidate_groups': ['x' * 50000]}}]

    async def execute(call, _context):
        return {'data': {}, 'wealth_cards': huge, 'card': {'card_id': 'W1'}}

    monkeypatch.setattr(nova, "execute_tool", execute)
    model = GraphModel([draft(node('n1', '汇总本月支出', domains=['bills']))],
                       node_calls={'n1': [PlannedCall(name='get_bill_analysis', arguments={})]})
    result = await nova_runtime.chat('看本月支出', [], model=model, context=context)
    saved = await latest_snapshot(context.db, 'u1', 'graph-session')
    stored = [item for graph in saved['graphs'] for item in graph['node_results']]
    assert stored and all('wealth_cards' not in item['result'] and item['result']['card'] == {'card_id': 'W1'}
                          for item in stored)
    assert any(call.get('result', {}).get('wealth_cards') == huge for call in result['tool_calls'])



def test_model_errors_are_grouped_into_fallback_categories():
    from backend.app.services.ai.llm.errors import LLMError as Error, error_category, user_reason
    assert Error('MODEL_HTTP_503').category == 'transient' and error_category('MODEL_TIMEOUT') == 'transient'
    assert Error('MODEL_RESPONSE_INVALID').category == 'invalid_output'
    assert error_category('MODEL_CONTEXT_LIMIT') == 'context'
    assert error_category('MODEL_HTTP_402') == 'unavailable' and user_reason('MODEL_HTTP_402') == '智能服务额度不足'
    assert error_category('SOMETHING_ELSE') == 'internal'


@pytest.mark.asyncio
async def test_invalid_model_output_in_a_node_is_corrected_and_retried(context, monkeypatch):
    """模型回复不合规（如工具调用超限）时，节点把原因告诉模型再试，不让整张图停下。"""
    async def execute(call, _context):
        return {'data': {'total_fen': 1}}

    monkeypatch.setattr(nova, 'execute_tool', execute)

    class FlakyModel(GraphModel):
        failed_once = False

        async def generate_with_tools(self, **kwargs):
            if not self.failed_once:
                self.failed_once = True
                raise LLMError('MODEL_RESPONSE_INVALID', detail='一次回复最多 13 个工具调用，上一次发出了 14 个；请分批发出。')
            self.seen = kwargs['messages']
            return await super().generate_with_tools(**kwargs)

    model = FlakyModel([draft(node('n1', '汇总本月支出', domains=['bills']))],
                       node_calls={'n1': [PlannedCall(name='get_bill_analysis', arguments={})]})
    result = await nova_runtime.chat('看本月支出', [], model=model, context=context)
    assert statuses(only(result)) == {'n1': 'done'}
    assert any('上一次发出了 14 个' in m['content'] for m in model.seen if m['role'] == 'system')


@pytest.mark.asyncio
async def test_a_failed_node_does_not_stop_the_rest_and_the_reply_explains_it(context, monkeypatch):
    """某个节点的模型调用失败只让这个节点失败（记下原因），后续节点照常执行；总结也失败时按节点状态兜底回复。"""
    async def execute(call, _context):
        return {'data': {'total_fen': 1}}

    monkeypatch.setattr(nova, 'execute_tool', execute)

    class PartlyDown(GraphModel):
        async def generate_with_tools(self, **kwargs):
            if current_node(kwargs['messages']) == 'n1':
                raise LLMError('MODEL_HTTP_503')
            return await super().generate_with_tools(**kwargs)

        async def generate_text(self, **kwargs):
            raise LLMError('MODEL_HTTP_402')

    plan = draft(node('n1', '汇总本月支出', domains=['bills']),
                 node('n2', '查看现有预算', domains=['bills'], depends_on=['n1']))
    model = PartlyDown([plan], node_calls={'n2': [PlannedCall(name='get_budget_status', arguments={})]})
    result = await nova_runtime.chat('看支出和预算', [], model=model, context=context)
    assert statuses(only(result)) == {'n1': 'failed', 'n2': 'done'}
    failed = next(n for n in only(result)['nodes'] if n['id'] == 'n1')
    assert failed['error'] == 'MODEL_HTTP_503' and failed['error_reason'] == '模型服务暂时繁忙或网络不稳定'
    reply = result['reply']
    assert reply.startswith('智能服务额度不足') and '汇总本月支出：未能完成（模型服务暂时繁忙或网络不稳定）' in reply
    assert '查看现有预算：已完成' in reply and '重试' in reply


def test_one_turn_may_add_up_to_graph_capacity():
    """一条消息列出很多件事时，一轮可新增到单图上限的节点，超出才判为格式无效。"""
    nodes = [node(f"n{i}", f"第{i}件事") for i in range(1, task_graph.MAX_GRAPH_NODES + 1)]
    assert len(draft(*nodes).new_nodes) == task_graph.MAX_GRAPH_NODES
    with pytest.raises(ValidationError):
        draft(*nodes, node("n99", "多出的一件事"))


class TextCaptureModel(GraphModel):
    """记录回答和总结时收到的消息；可让第一次回答抛出异常，或让总结故意慢于时限。"""

    def __init__(self, graphs, *, fail_first_text=False, slow_summary=0, **kwargs):
        super().__init__(graphs, **kwargs)
        self.fail_first_text, self.slow_summary = fail_first_text, slow_summary
        self.text_prompts = []

    async def generate_text(self, **kwargs):
        self.text_prompts.append(kwargs['messages'])
        if self.fail_first_text:
            self.fail_first_text = False
            raise RuntimeError('unexpected failure inside a node')
        if self.slow_summary:
            await asyncio.sleep(self.slow_summary)
        return SimpleNamespace(data="已按计划处理。")


def _texts(model):
    return [item['content'] for messages in model.text_prompts for item in messages if isinstance(item.get('content'), str)]


def test_salvage_keeps_valid_nodes_and_names_the_dropped_ones():
    valid = [task_graph.SpaceNode(graph='new1', **item.model_dump()).model_dump(mode='json') for item in BUDGET_NODES]
    invalid = {'id': 'n5', 'goal': '汇总全部事项', 'kind': 'answer', 'graph': 'new1', 'done_when': '汇总完成',
               'domains': ['bills', 'subscriptions', 'cards', 'wealth', 'calendar']}
    delta, dropped = task_graph._salvage(json.dumps({'new_nodes': [*valid, invalid], 'rationale': '先查后定'}))
    assert [item.id for item in delta.new_nodes] == ['n1', 'n2', 'n3', 'n4']
    assert dropped == ['“汇总全部事项”这一项没能安排（规划结果格式不合规）']
    many = [{**valid[0], 'id': f'm{i}', 'goal': f'第{i}项'} for i in range(task_graph.MAX_NODES + 2)]
    delta, dropped = task_graph._salvage(json.dumps({'new_nodes': many, 'rationale': 'r'}))
    assert len(delta.new_nodes) == task_graph.MAX_NODES and len(dropped) == 2
    assert task_graph._salvage('not json') == (None, []) and task_graph._salvage(None) == (None, [])


@pytest.mark.asyncio
async def test_plan_still_invalid_after_repair_runs_the_valid_nodes(context):
    plan = json.loads(BUDGET_PLAN.model_dump_json())
    plan['new_nodes'].append({'id': 'n5', 'goal': '汇总全部事项', 'kind': 'answer', 'graph': 'new1',
                              'done_when': '汇总完成', 'domains': ['bills', 'subscriptions', 'cards', 'wealth', 'calendar']})
    final = LLMError('MODEL_SCHEMA_INVALID', detail='new_nodes.4.domains: List should have at most 4 items')
    final.raw_output = json.dumps(plan, ensure_ascii=False)
    model = TextCaptureModel([LLMError('MODEL_SCHEMA_INVALID'), final])
    result = await nova_runtime.chat('规划', [], model=model, context=replace(context, request_id='salvage-1'))
    assert [item['id'] for item in only(result)['nodes']] == ['n1', 'n2', 'n3', 'n4']
    assert any('“汇总全部事项”这一项没能安排' in text and '单独再说一次' in text for text in _texts(model))


@pytest.mark.asyncio
async def test_unexpected_error_fails_only_that_node(context, monkeypatch):
    async def execute(call, _context):
        return {'data': {'total_fen': 1}}

    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '解释预算方法', kind='answer'), node('n2', '查询账单', domains=['bills']))
    model = TextCaptureModel([plan], fail_first_text=True, calls=[PlannedCall(name='get_bill_analysis')])
    result = await nova_runtime.chat('规划', [], model=model, context=replace(context, request_id='isolate-1'))
    graph = only(result)
    assert statuses(graph) == {'n1': 'failed', 'n2': 'done'}
    failed = next(item for item in graph['nodes'] if item['id'] == 'n1')
    assert failed['error'] == 'GRAPH_NODE_ERROR' and '重试' in failed['next_step']


@pytest.mark.asyncio
async def test_near_the_time_limit_no_new_step_starts_and_reply_says_continue(context, monkeypatch):
    monkeypatch.setattr(graph_runner, 'NODE_START_RESERVE', 10 ** 6)
    model = TextCaptureModel([BUDGET_PLAN])
    result = await nova_runtime.chat('规划', [], model=model, context=replace(context, request_id='budget-1'))
    assert set(statuses(only(result)).values()) <= {'planned', 'blocked'}
    assert any(graph_runner.TIME_LIMIT_NOTE in text for text in _texts(model))
    assert result['reply'] == '已按计划处理。'


@pytest.mark.asyncio
async def test_summary_that_would_overrun_the_turn_falls_back_to_status(context, monkeypatch):
    monkeypatch.setattr(graph_runner, 'NODE_START_RESERVE', 10 ** 6)
    monkeypatch.setattr(graph_runner, 'SUMMARY_MARGIN', graph_runner.TURN_SECONDS)
    model = TextCaptureModel([BUDGET_PLAN], slow_summary=3)
    result = await nova_runtime.chat('规划', [], model=model, context=replace(context, request_id='budget-2'))
    assert '总结回复没来得及生成' in result['reply'] and '说“继续”即可接着办' in result['reply']


DSML_REPLY = '<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="finish_node">\n</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>'


class ScriptedTextModel(TextCaptureModel):
    def __init__(self, graphs, texts, **kwargs):
        super().__init__(graphs, **kwargs)
        self.texts = list(texts)

    async def generate_text(self, **kwargs):
        self.text_prompts.append(kwargs['messages'])
        return SimpleNamespace(data=self.texts.pop(0) if self.texts else '已按计划处理。')


@pytest.mark.asyncio
async def test_answer_step_markup_is_rewritten_and_later_steps_get_a_follow_up(context, monkeypatch):
    async def execute(call, _context):
        return {'data': {'total_fen': 1}}

    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '查询账单', domains=['bills']),
                 node('n2', '分析账单', kind='answer', depends_on=['n1']),
                 node('n3', '查询预算', domains=['bills'], depends_on=['n2']))
    model = ScriptedTextModel([plan], [DSML_REPLY, '本月支出正常。', '预算也已查好。'],
                              calls=[PlannedCall(name='get_bill_analysis')],
                              node_calls={'n3': [PlannedCall(name='get_budget_status')]})
    result = await nova_runtime.chat('看账单', [], model=model, context=replace(context, request_id='markup-1'))
    assert statuses(only(result)) == {'n1': 'done', 'n2': 'done', 'n3': 'done'}
    assert 'DSML' not in result['reply'] and result['reply'] == '本月支出正常。\n\n预算也已查好。'
    texts = _texts(model)
    assert any(graph_runner.TEXT_ONLY_RULE in text for text in texts)
    assert any('上面的回答已经发给用户' in text for text in texts)


@pytest.mark.asyncio
async def test_no_follow_up_when_the_answer_is_the_last_step(context, monkeypatch):
    async def execute(call, _context):
        return {'data': {'total_fen': 1}}

    monkeypatch.setattr(nova, 'execute_tool', execute)
    plan = draft(node('n1', '查询账单', domains=['bills']), node('n2', '分析账单', kind='answer', depends_on=['n1']))
    model = ScriptedTextModel([plan], ['本月支出正常。'], calls=[PlannedCall(name='get_bill_analysis')])
    result = await nova_runtime.chat('看账单', [], model=model, context=replace(context, request_id='markup-2'))
    assert result['reply'] == '本月支出正常。' and len(model.text_prompts) == 1
