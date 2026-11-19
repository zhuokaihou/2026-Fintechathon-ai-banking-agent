"""版本化模拟资金配置规则，全部金额来自确定性计算。"""

from decimal import ROUND_DOWN
from datetime import date,timedelta
from .wealth import advance_business


def liquidity_days(product: dict) -> int:
    """Use each version's calendar rather than multiplying business days by two."""
    rules=product['rules']; start=date.fromisoformat(product.get('nav_date') or '2026-09-30')
    confirmed=advance_business(start,rules.get('confirm_business_days',0),rules['calendar_version'])
    unlocked=confirmed+timedelta(days=rules['holding_days'])
    cash=advance_business(unlocked,rules['cash_business_days'],rules['calendar_version'])
    return (cash-start).days


