"""理财卡：本人能操作的控件、模型读卡看到的可选项、模型写卡字段的取值范围必须完全一致。"""
import json
import typing
from pathlib import Path

import pytest

from backend.app.domain import wealth_card_form as form
from backend.app.services.ai import graph_runner, wealth_card_tools, wealth_read_tools
from backend.app.services.ai.task_cards import READ_ONLY_SCHEMA, TOOL_NAME
from backend.app.services.ai.task_cards import wealth as card

ROOT = Path(__file__).resolve().parents[2]

# 写卡/读数据参数中对应卡上控件的字段 → 控件。新增与卡上控件对应的字段时须登记在这里。
WRITE_FIELDS = [
    (card.PurchaseChanges, "search_mode", "search_mode"),
    (card.PurchaseChanges, "category", "category"),
    (card.PlanningChanges, "budget_field", "budget_field"),
    (card.PlanningChanges, "batch_bucket", "pool"),
    (card.HoldingChange, "input_mode", "input_mode"),
    (card.ReturnsChanges, "period", "period"),
    (card.ViewChanges, "chart_period", "chart_period"),
    (wealth_card_tools.PurchaseTaskArguments, "category", "category"),
    (wealth_card_tools.PlanningTaskArguments, "budget_field", "budget_field"),
    (wealth_card_tools.RedemptionQuantity, "type", "input_mode"),
    (wealth_card_tools.ReturnsCardArguments, "period", "period"),
    (wealth_read_tools.ProductSearchArguments, "category", "category"),
    (wealth_read_tools.ProductDetailArguments, "period", "chart_period"),
    (wealth_read_tools.ReturnsArguments, "period", "period"),
]
# 写卡字段所在的卡片种类（command.kind）。
CARD_KINDS = {card.PurchaseChanges: ("recommend", "purchase"), card.PlanningChanges: ("planning",),
              card.HoldingChange: ("positions", "redeem"), card.ReturnsChanges: ("returns",),
              card.ViewChanges: ("detail",)}


def literal_values(annotation) -> set[str]:
    values = set()
    for arg in typing.get_args(annotation) or (annotation,):
        if typing.get_origin(arg) is typing.Literal:
            values.update(typing.get_args(arg))
    if typing.get_origin(annotation) is typing.Literal:
        values.update(typing.get_args(annotation))
    return values


@pytest.mark.parametrize("model,field,control", WRITE_FIELDS)
def test_write_field_range_equals_card_choices(model, field, control):
    assert literal_values(model.model_fields[field].annotation) == set(form.choices(control))


@pytest.mark.parametrize("model,field,control", [item for item in WRITE_FIELDS if item[0] in CARD_KINDS])
def test_every_writable_control_is_readable_on_its_card(model, field, control):
    for kind in CARD_KINDS[model]:
        view = card.card_view({"task_id": "NW-test", "command": {"kind": kind}, "view_context": {}})
        choices = view["options"][control]["choices"]
        assert [item["value"] for item in choices] == list(form.choices(control))
        assert [item["label"] for item in choices] == list(form.choices(control).values())


def test_frontend_copy_matches_backend_definition():
    copy = json.loads((ROOT / "frontend/src/components/Wealth/formOptions.json").read_text(encoding="utf-8"))
    expected = {control: {"label": label, "choices": [{"value": value, "label": text} for value, text in options.items()]}
                for control, (label, options) in form.CONTROLS.items()}
    assert copy == expected


def test_candidates_carry_the_pool_name_shown_on_the_card():
    view = card.card_view({"task_id": "NW-test", "command": {"kind": "planning"}, "view_context": {
        "visible_products": [{"product_id": "000001", "name": "示例", "bucket": "stable"}]}})
    assert view["options"]["candidates"][0]["bucket_label"] == "稳健候选池"


def test_nodes_without_card_writes_get_the_read_only_card_tool():
    catalog = {"businesses": [{"domain": "wealth", "queries": [{"tool": "search_wealth_products"}],
                               "operations": [{"tool": TOOL_NAME}]}]}
    allowed = {"search_wealth_products", TOOL_NAME, "read_task_history"}
    query = {"kind": "query", "domains": ["wealth"]}
    prepare = {"kind": "prepare", "domains": ["wealth"]}
    assert TOOL_NAME in graph_runner._tools_for(query, catalog, allowed)
    assert not graph_runner._card_writable(query, catalog)
    assert graph_runner._card_writable(prepare, catalog)
    properties = READ_ONLY_SCHEMA["function"]["parameters"]["properties"]
    assert properties["action"].get("const", properties["action"].get("enum", [None])[0]) == "read"
    assert not any(name.startswith("wealth_") for name in properties)


def test_redemption_mode_is_neither_on_the_card_nor_writable():
    """赎回卡上没有“赎回方式”，模型也不能填写或读到它。"""
    assert "redemption_mode" not in form.CONTROLS
    assert "redemption_mode" not in card.HoldingChange.model_fields
    assert "mode" not in wealth_card_tools.RedemptionTaskArguments.model_fields
    view = card.card_view({"task_id": "NW-test", "command": {"kind": "redeem", "redemption_mode": "quick"},
                           "view_context": {"redemption_inputs": {"P1": {"mode": "units", "value": "1", "redemption": "quick"}}}})
    assert "redemption_mode" not in view["options"] and "redemption_mode" not in view["fields"]
    assert all("redemption" not in item for item in view["fields"]["holding_inputs"])
