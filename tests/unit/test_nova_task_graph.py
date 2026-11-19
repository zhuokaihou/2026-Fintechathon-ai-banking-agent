"""NOVA persists a task graph and executes tools within ready nodes."""
from dataclasses import replace
from types import SimpleNamespace
import json

import pytest
import pytest_asyncio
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

DOMAINS = {"bills", "planning", "scheduled_tasks"}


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
    node("n2", "查看现有预算", domains=["planning"]),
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


@pytest_asyncio.fixture
async def context(monkeypatch):
    monkeypatch.setenv("NOVA_TASK_GRAPH", "1")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        db.add(NovaConversationORM(conversation_id="graph-session", user_id="u1", title_ciphertext="test"))
        await db.commit()
        yield ToolContext("u1", db, PageContext(), original_message="规划", request_id="r1",
                          session_id="graph-session")
    await engine.dispose()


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
    invalid, errors = task_graph.check([node('n1', '等待确认', kind='await_user',
                                             domains=['scheduled_tasks'])], DOMAINS)
    assert invalid == [] and '缺少对应的任务卡准备节点' in errors[0]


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


def test_adding_to_a_partially_cancelled_graph_preserves_its_branches():
    space = bound_space({"graph_id": "TG-old", "state": "partially_cancelled", "nodes": [
        {**stored_node("n1", "已撤销转账", kind="prepare", domains=["transfer"], status="cancelled"),
         "task_ids": ["T1"]},
        {**stored_node("n2", "准备日程", kind="prepare", domains=["calendar"], status="done"), "task_ids": ["C1"]},
        {**stored_node("n3", "等待确认日程", kind="await_user", domains=["calendar"], depends_on=["n2"],
                       status="waiting_user"), "task_ids": ["C1"]}]})
    updated, errors = task_graph.apply(space, draft(node("n4", "日程确认后提醒", kind="answer", depends_on=["n3"]),
                                                    graph="TG-old"), CATALOG, "r2")
    assert errors == []
    assert statuses(task_graph.graph_of(updated, "TG-old")) == {
        'n1': 'cancelled', 'n2': 'done', 'n3': 'waiting_user', 'n4': 'planned'}


TRANSFER_AND_CALENDAR = draft(
    node("n1", "查看本月账单", domains=["bills"]),
    node("n2", "准备给张三的转账", kind="prepare", domains=["transfer"]),
    node("n3", "本人确认转账", kind="await_user", domains=["transfer"], depends_on=["n2"]),
    node("n4", "转账后提醒我记账", kind="answer", depends_on=["n3"]),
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


def test_orphaned_confirmation_from_older_snapshot_cannot_be_resumed():
    graph = _planned(draft(node('n1', '确认联系人', domains=['contacts'])))
    graph['nodes'].append({**node('n2', '等待确认转账', kind='await_user', domains=['transfer'],
                                 depends_on=['n1']).model_dump(), 'status': 'failed', 'level': 1})
    graph.update(graph_id='TG-invalid', version=2, execution_mode='bound')
    assert not task_graph.resumable(graph)


def test_confirmation_uses_its_existing_card_link_on_resume():
    waiting = {**node('n1', '本人确认', kind='await_user', domains=['transfer']).model_dump(),
               'task_ids': ['T1'], 'status': 'waiting_user'}
    graph = {'nodes': [waiting], 'execution_mode': 'bound'}
    assert graph_runner._await_cards(waiting, graph, {'T1': {'state': 'done'}}) == 'done'


def test_card_states_carry_a_content_digest_hidden_from_public_views():
    first = task_graph_status._card_state({'id': 'C1', 'type': 'collection', 'status': 'DRAFT', 'completed': False,
                                           'description': {'split_equally': False}})
    second = task_graph_status._card_state({'id': 'C1', 'type': 'collection', 'status': 'DRAFT', 'completed': False,
                                            'description': {'split_equally': True}})
    assert first['state'] == second['state'] == 'waiting_user' and first['digest'] != second['digest']
    assert task_graph_status.public_states({'C1': first}) == {'C1': {'type': 'collection', 'state': 'waiting_user'}}


