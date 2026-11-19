"""Collection replies describe the split mode actually written, and the schema explains it."""
from backend.app.services.ai import collection_manager as manager


def test_mode_line_reports_the_written_amount_and_split():
    assert manager._mode_line({'amount_fen': 30000, 'split_equally': True}) == '当前方式：AA 均分总额300.00元。'
    assert manager._mode_line({'amount_fen': 30000, 'split_equally': False}) == '当前方式：每人各付300.00元。'
    assert manager._mode_line({'amount_fen': None, 'split_equally': True}) == '当前方式：AA 均分，总额待填写。'
    assert manager._mode_line({'amount_fen': None, 'split_equally': False}) == '当前方式：按每人金额，金额待填写。'


def test_schema_separates_editing_a_setting_from_cancelling_the_card():
    from backend.app.services.ai.task_cards import TOOL_DESCRIPTION
    from backend.app.services.ai.task_cards.collection import CollectionFieldValues
    fields = CollectionFieldValues.model_json_schema()['properties']
    assert 'update' in TOOL_DESCRIPTION and 'cancel' in TOOL_DESCRIPTION
    assert '总额' in fields['split_equally']['description'] and '各付' in fields['split_equally']['description']
    assert '多张卡' in TOOL_DESCRIPTION
