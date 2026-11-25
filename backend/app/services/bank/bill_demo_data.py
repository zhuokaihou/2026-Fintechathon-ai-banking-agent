"""Deterministic fictional bill history, frozen at 2026-11-24 (Beijing)."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
AS_OF = datetime(2026, 11, 24, tzinfo=TZ)
PREFIX = "BD1-"
USER_ID, PRIMARY = "U001", "A001"
RESERVE, SHOP_USER, SHOP_ACCOUNT = "BD1-SAVINGS", "BD1-SHOP", "BD1-SHOP-ACCOUNT"
SHOP_NAME, MARKER = "演示生活百货", "虚构账单演示 v1"


@dataclass(frozen=True)
class DemoTransaction:
    tx_id: str
    timestamp: datetime
    amount_fen: int
    category: str
    counterparty: str
    note: str
    type: str = "purchase"
    account_id: str = PRIMARY
    status: str = "completed"
    tags: tuple[str, ...] = ()


def split_amount(total, count):
    weights = [7 + i * 11 % 13 for i in range(count)]
    values = [total * w // sum(weights) for w in weights]
    for i in range(total - sum(values)):
        values[i % count] += 1
    return values


def demo_transactions():
    rows = []

    def add(key, month, day, amount, category, merchant, *, kind="purchase",
            account=PRIMARY, status="completed", tags=(), note="", minute=0):
        at = datetime(2026, month, day, 12, tzinfo=TZ) + timedelta(minutes=minute)
        rows.append(DemoTransaction(PREFIX + key, at.astimezone(timezone.utc), amount,
                    category, merchant, f"{MARKER} · {note or category}", kind, account, status, tags))

    names = {
        "dining": ["演示家常菜", "演示面馆", "演示食堂", "演示轻食", "演示咖啡店", "演示咖啡店·大学路店", "演示外卖", "演示火锅"],
        "shopping": ["演示超市", "演示日用商城", "演示运动店", "演示服装店", "演示数码店", "演示便利店"],
        "transport": ["演示地铁", "演示网约车", "演示高铁", "演示公交"],
        "entertainment": ["演示电影院", "演示游戏商城", "演示游乐园", "演示剧场"],
        "education": ["演示课程平台", "演示教材中心", "演示学习资料", "演示语言课堂", "演示技术课程"],
        "other": ["演示水电缴费", "演示洗衣店", "演示社区门诊", "演示家居维修", "演示生活服务"],
    }
    previous = dict(dining=135000, shopping=140000, transport=60000,
                    entertainment=50000, education=60000, other=200000)
    current = dict(dining=216000, shopping=298000, transport=76000,
                   entertainment=66000, education=84000, other=250000)
    counts = dict(dining=42, shopping=16, transport=18, entertainment=6, education=5, other=9)
    old_counts = dict(dining=30, shopping=10, transport=12, entertainment=4, education=4, other=8)
    for month in (8, 9, 10, 11):
        for cat, total in (current if month == 11 else previous).items():
            count = (counts if month == 11 else old_counts)[cat]
            if month in (8, 9):
                total = total * (80 if month == 8 else 90) // 100
            specials = []
            if month == 11 and cat == "shopping":
                specials = [("headphones", 11, 129900, "演示数码店", "数码耳机"),
                            ("clothes", 12, 29900, SHOP_NAME, "服装，随后全额退款")]
            if month == 10 and cat == "shopping":
                specials = [("shoes", 15, 69900, SHOP_NAME, "运动鞋，次月部分退款")]
            if month == 11 and cat == "other":
                specials = [("rent", 22, 220000, "演示公寓租金", "提前三天支付本月房租"),
                            ("book1", 7, 6000, "演示书店", "书籍，留待现场纠正分类"),
                            ("book2", 17, 8000, "演示书店", "书籍，留待现场应用商户规则")]
            for key, day, amount, merchant, note in specials:
                tag = "固定支出" if key == "rent" else "待核对" if key.startswith("book") else "数码购置" if key == "headphones" else "日常生活"
                add(f"{month}-{key}", month, day, amount, cat, merchant, tags=(tag,), note=note)
            for i, amount in enumerate(split_amount(total-sum(s[2] for s in specials), count-len(specials))):
                tag = "学习提升" if cat == "education" else "周末出游" if cat in ("transport", "entertainment") else "日常生活"
                add(f"{month}-{cat}-{i:02}", month, 1+i*7 % 23, amount, cat,
                    names[cat][i % len(names[cat])], tags=(tag,), minute=30+i*8)
        for name, day, amount in [("网易云音乐", 12, 1500), ("腾讯视频", 16, 2500),
                                  ("演示云存储", 20, 3500 if month == 11 else 2500)]:
            add(f"{month}-sub-{day}", month, day, amount, "subscription", name,
                kind="subscription", tags=("固定支出",))
        if month == 11:
            add("11-sub-duplicate", 11, 16, 2500, "subscription", "腾讯视频", kind="subscription",
                tags=("待核对",), note="两分钟内同额扣费，待本人核对", minute=2)
        else:
            add(f"{month}-sub-notes", month, 21, 1000, "subscription", "演示笔记会员", kind="subscription", tags=("固定支出",))
            # Usually paid on the 25th; November is three days early.
            add(f"{month}-rent", month, 25, 220000, "other", "演示公寓租金", tags=("固定支出",))
            for i, (cat, amount) in enumerate([( "dining", 30000), ("shopping", 30000),
                    ("transport", 16000), ("entertainment", 10000), ("education", 10000), ("other", 10000)]):
                add(f"{month}-tail-{cat}", month, 26+i % 5, amount, cat, names[cat][0], tags=("日常生活",), minute=i*20)
        add(f"{month}-salary", month, 5, 1800000, "salary", "演示科技公司", kind="salary", tags=("固定收入",), note="每月固定工资")
    add("11-refund-full", 11, 19, 29900, "shopping", SHOP_NAME, kind="refund", note="服装全额退款")
    add("11-refund-part", 11, 21, 20100, "shopping", SHOP_NAME, kind="refund", note="10月运动鞋部分退款")
    add("11-friend", 11, 9, 80000, "transfer", "演示朋友（他行）", kind="transfer_in", note="朋友归还借款")
    add("11-family", 11, 13, 150000, "transfer", "演示家人（他行）", kind="transfer_out", note="家庭转账")
    add("11-internal-out", 11, 18, 200000, "transfer", RESERVE, kind="transfer_out", note="本人储蓄账户互转")
    add("11-internal-in", 11, 18, 200000, "transfer", PRIMARY, kind="transfer_in", account=RESERVE, note="本人储蓄账户互转")
    add("11-failed", 11, 14, 88800, "shopping", "演示数码店", status="failed", note="失败交易不计入统计")
    add("11-cancelled", 11, 15, 58800, "shopping", "演示日用商城", status="cancelled", note="取消交易不计入统计")
    for original in ("10-shoes", "11-clothes", "11-refund-full", "11-refund-part"):
        source = next(r for r in rows if r.tx_id == PREFIX+original)
        rows.append(DemoTransaction(source.tx_id+"-m", source.timestamp, source.amount_fen,
                    source.category, PRIMARY, source.note,
                    "merchant_sale" if source.type == "purchase" else "refund_out", SHOP_ACCOUNT))
    return sorted(rows, key=lambda r: (r.timestamp, r.tx_id))
