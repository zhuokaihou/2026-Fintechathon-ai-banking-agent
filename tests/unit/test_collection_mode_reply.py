"""Collection replies describe the split mode actually written, and the schema explains it."""
from backend.app.services.ai import collection_manager as manager


def test_mode_line_reports_the_written_amount_and_split():
    # AA 含本人均分：两位付款人加本人共 3 人，每人 100 元。
    assert manager._mode_line({'amount_fen': 30000, 'split_equally': True, 'selected_payer_user_ids': ['U2', 'U3']}) == \
        '当前方式：AA 均分总额300.00元，含本人共3人，每位付款人应付100.00元。'
    assert manager._mode_line({'amount_fen': 30000, 'split_equally': True}) == '当前方式：AA 均分总额300.00元（含本人），付款人待选择。'
    assert manager._mode_line({'amount_fen': 30000, 'split_equally': True, 'selected_payer_user_ids': ['U2']}) == \
        '当前方式：AA 均分总额300.00元，含本人共2人，每位付款人应付150.00元。'
    assert manager._mode_line({'amount_fen': 10000, 'split_equally': True, 'selected_payer_user_ids': ['U2', 'U3']}) == \
        '当前方式：AA 均分总额100.00元（含本人），含本人共3人时无法精确均分到分。'
    assert manager._mode_line({'amount_fen': 30000, 'split_equally': False}) == '当前方式：每人各付300.00元。'
    assert manager._mode_line({'amount_fen': None, 'split_equally': True}) == '当前方式：AA 均分（含本人），总额待填写。'
    assert manager._mode_line({'amount_fen': None, 'split_equally': False}) == '当前方式：按每人金额，金额待填写。'


def test_schema_separates_editing_a_setting_from_cancelling_the_card():
    from backend.app.services.ai.task_cards import TOOL_DESCRIPTION
    from backend.app.services.ai.task_cards.collection import CollectionFieldValues
    fields = CollectionFieldValues.model_json_schema()['properties']
    assert 'update' in TOOL_DESCRIPTION and 'cancel' in TOOL_DESCRIPTION
    assert '总额' in fields['split_equally']['description'] and '各付' in fields['split_equally']['description']
    assert '多张卡' in TOOL_DESCRIPTION


def test_aa_split_counts_the_requester_as_one_share():
    """5 人吃 500 元、向 4 位联系人收款：含本人均分，每位付款人 100 元。"""
    assert manager.per_payer_fen(50000, True, 4) == 10000
    assert manager.per_payer_fen(50000, False, 4) == 50000
    assert manager.per_payer_fen(10000, True, 2) is None  # 3 人分 100 元无法精确到分
    assert manager.per_payer_fen(50000, True, 0) is None
    assert manager.per_payer_fen(None, True, 4) is None
