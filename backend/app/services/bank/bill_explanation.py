"""Exact arithmetic attribution, with scoped transaction evidence."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select
from .bill_service import Tx, CONSUMPTION, LABELS, category_expr, interval, transaction_view, money


def rounded(value):
    return int(Decimal(value).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


async def explain_changes(db, predicates, bounds, *, user_id):
    from .bill_foundation import metadata_views
    metadata = {}
    names = {}
    groups = defaultdict(lambda: [[], []])
    for index, (start, end) in enumerate([(bounds['start'], bounds['end_exclusive']),
                                         (bounds['previous_start'], bounds['previous_end_exclusive'])]):
        rows = (await db.execute(select(Tx, category_expr()).where(
            *interval(predicates, start, end), Tx.type.in_(CONSUMPTION)).order_by(Tx.timestamp.desc(), Tx.tx_id))).all()
        metadata.update(await metadata_views(db, user_id, [tx.tx_id for tx, _ in rows]))
        for tx, cat in rows:
            meta = metadata.get(tx.tx_id, {})
            identity = meta.get('merchant_id') or tx.counterparty
            names[identity] = meta.get('merchant_name') or tx.counterparty
            groups[(cat, identity)][index].append(tx)
    drivers = []
    for (category, identity), (current, previous) in groups.items():
        merchant = names[identity]
        cur, prev = sum(t.amount_fen for t in current), sum(t.amount_fen for t in previous)
        cn, pn = len(current), len(previous)
        change = cur - prev
        if not change:
            continue
        if cn and pn:
            frequency = rounded(Decimal(cn - pn) * Decimal(prev) / pn)
            unit = change - frequency  # rounding residual stays here: exact reconciliation
            entry = 0
            text = f'交易次数 {pn} → {cn}；次数变化贡献 {money(frequency)}，平均单笔金额变化贡献 {money(unit)}。'
        else:
            frequency = unit = 0
            entry = change
            text = f"{'本期出现，上期无同商户同分类记录' if cn else '上期有记录，本期未出现'}，差额 {money(entry)}。"
        large = cn == 1 and pn == 0 and category != 'subscription' and cur >= 100000
        if large:
            text += '这是本期新出现的单笔大额消费；尚不能认定长期不再发生。'
        drivers.append(dict(category=category, merchant=merchant, current_fen=cur, previous_fen=prev,
                            current_count=cn, previous_count=pn, change_fen=change,
                            frequency_effect_fen=frequency, unit_amount_effect_fen=unit, entry_exit_effect_fen=entry,
                            new_large_single=large, explanation=text,
                            current_evidence=[transaction_view(t, metadata.get(t.tx_id)) for t in current[:5]],
                            previous_evidence=[transaction_view(t, metadata.get(t.tx_id)) for t in previous[:5]]))
    drivers.sort(key=lambda d: (-abs(d['change_fen']), d['category'], d['merchant']))
    return dict(total_change_fen=sum(d['change_fen'] for d in drivers),
                frequency_effect_fen=sum(d['frequency_effect_fen'] for d in drivers),
                unit_amount_effect_fen=sum(d['unit_amount_effect_fen'] for d in drivers),
                entry_exit_effect_fen=sum(d['entry_exit_effect_fen'] for d in drivers), drivers=drivers,
                notices=['按商户和消费类别比较。未识别的商户沿用交易原名。',
                         '平均单笔金额按消费金额除以交易笔数计算。',
                         '本期和上期各展示最多 5 笔流水，合计包含全部符合条件的交易。'])
