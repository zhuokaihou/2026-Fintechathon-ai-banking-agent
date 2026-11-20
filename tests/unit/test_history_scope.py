from backend.app.services.ai import history_scope as hs


def _scope():
    graphs = [{'graph_id': 'g1', 'state': 'completed', 'rationale': '给张三转账500元', 'nodes': []},
              {'graph_id': 'g2', 'state': 'waiting_user', 'rationale': '', 'nodes': [{'goal': '申购债券基金'}]}]
    return hs.Scope(graphs=graphs, closed={'g1'}, card_states={},
                    request_graphs={'r1': {'g1'}, 'r2': {'g2'}, 'r3': {'g1'}, 'r5': {'g1'}})


def _turn(request_id, text):
    return [{'role': 'user', 'content': text, 'request_id': request_id},
            {'role': 'assistant', 'content': '好的', 'request_id': request_id}]


def test_closed_graph_messages_leave_default_context():
    messages = [*_turn('r1', '给张三转500'), *_turn('r2', '买债券基金'), *_turn('r3', '转账备注改一下'),
                *_turn('r4', '你好'), *_turn('r5', '刚才确认了')]
    kept = [item['content'] for item in hs.scoped_messages(messages, _scope()) if item['role'] == 'user']
    # r1/r3 只涉及已结束的 g1；r5 是上一轮，照常保留；r4 不属于任何任务图
    assert kept == ['买债券基金', '你好', '刚才确认了']


def test_loose_messages_are_capped():
    messages = [item for i in range(5) for item in _turn(f'chat{i}', f'闲聊{i}')]
    kept = hs.scoped_messages(messages, _scope())
    assert [item['content'] for item in kept if item['role'] == 'user'] == ['闲聊3', '闲聊4']


def test_index_lists_closed_graphs_only():
    assert hs.index(_scope()) == [{'graph_id': 'g1', 'state': 'completed', 'summary': '给张三转账500元'}]
    assert _scope().belongs_to_closed('r1') and not _scope().belongs_to_closed('r2')
    assert not _scope().belongs_to_closed('unknown')
