"""The capability directory is read-only and reflects registered NOVA tools."""

import pytest

from backend.app.services.ai import nova
from backend.app.services.ai.capability_catalog import describe_capabilities, skill_tools, task_tools
from backend.app.services.ai.skill_registry import NAMES as SKILL_NAMES


@pytest.mark.asyncio
async def test_capability_tool_lists_current_businesses_without_identity():
    result = await nova.execute_tool({
        "function": {"name": "describe_bank_capabilities", "arguments": "{}"},
    })
    assert result["data_kind"] == "service_catalog"
    domains = {item["domain"] for item in result["businesses"]}
    assert {"accounts", "bills", "planning", "contacts", "transfer", "collection",
            "cards", "subscriptions", "calendar", "shops", "wealth", "time"} <= domains
    for business in result["businesses"]:
        for feature in [*business["queries"], *business["operations"]]:
            assert feature["tool"] in nova.TOOL_REGISTRY
    transfer = next(item for item in result["businesses"] if item["domain"] == "transfer")
    collection = next(item for item in result["businesses"] if item["domain"] == "collection")
    assert "本人主动把钱付给别人" in transfer["operations"][0]["description"]
    assert "请别人把钱付给本人" in collection["operations"][0]["description"]
    # 容易混淆的业务带有资金方向的边界说明。
    assert "本人 → 别人" in transfer["scope"] and "别人 → 本人" in collection["scope"]
    assert all("completion" not in feature for item in result["businesses"]
               for feature in [*item["queries"], *item["operations"]])


def test_capability_catalog_hides_unregistered_features():
    result = describe_capabilities({"get_current_time", "manage_task_card"})
    # 统一任务卡工具服务所有办理类业务，因此这些业务都只剩办理项；未注册的查询工具全部隐藏。
    assert {item["domain"] for item in result["businesses"]} == {
        "time", "transfer", "collection", "contacts", "bills", "cards", "subscriptions", "calendar", "scheduled_tasks",
        "shops", "wealth"}
    assert all(item["queries"] == [] for item in result["businesses"] if item["domain"] != "time")
    transfer = next(item for item in result["businesses"] if item["domain"] == "transfer")
    assert transfer["queries"] == []
    assert [item["tool"] for item in transfer["operations"]] == ["manage_task_card"]


def test_catalog_metadata_is_consistent_and_hidden_from_model():
    registered = set(nova.TOOL_REGISTRY)
    assert task_tools() <= registered
    assert set(skill_tools()) <= set(SKILL_NAMES)
    for business in describe_capabilities(registered)["businesses"]:
        for feature in [*business["queries"], *business["operations"]]:
            assert set(feature) == {"tool", "description"}
