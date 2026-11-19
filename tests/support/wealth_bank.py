"""理财工具测试：替换各理财工具模块使用的银行接口。"""
from backend.app.services.ai import wealth_agent, wealth_risk


def patch_wealth_bank(monkeypatch, factory):
    for module in (wealth_agent, wealth_risk):
        monkeypatch.setattr(module, 'HttpWealthBankApi', factory)
