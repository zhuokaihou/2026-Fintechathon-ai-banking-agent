"""Subscription charge evidence. Links only by owned debit account and exact merchant."""
from .account_scope import isolated_account_ids

from collections import defaultdict
from sqlalchemy import select
from ...models.subscription import SubscriptionORM
from ...schemas.bills import BillQuery
from .bill_service import Tx, aware, bounds, scope, interval, transaction_view, money


async def subscription_insights(db, user_id, query: BillQuery, *, now=None):
    query = query.model_copy(update={'category': None})
    b = bounds(query, now)
    predicates = await scope(db, user_id, query)
    records = (await db.scalars(select(Tx).where(*interval(predicates, b['previous_start'], b['end_exclusive']),
                                                Tx.type == 'subscription').order_by(Tx.timestamp.desc(), Tx.tx_id))).all()
    from .bill_foundation import metadata_views
    from ...models.bill_foundation import BillMerchantAliasORM as Alias, BillMerchantORM as Merchant
    metadata = await metadata_views(db, user_id, [tx.tx_id for tx in records])
    aliases = {a.normalized_name: a.merchant_id for a in (await db.scalars(select(Alias).where(Alias.user_id == user_id))).all()}
    names = {m.merchant_id:m.display_name for m in (await db.scalars(select(Merchant).where(Merchant.user_id == user_id))).all()}
    from .bill_foundation import normalize
    def identity(name):
        return aliases.get(normalize(name), name)
    groups = defaultdict(lambda: {'current': [], 'previous': [], 'subscriptions': []})
    for tx in records:
        group = groups[(tx.account_id, metadata.get(tx.tx_id, {}).get('merchant_id') or identity(tx.counterparty))]
        when = aware(tx.timestamp)
        if b['start'] <= when < b['end_exclusive']:
            group['current'].append(tx)
        elif b['previous_start'] <= when < b['previous_end_exclusive']:
            group['previous'].append(tx)
    # Use the bank scope for account eligibility, including research-account exclusion.
    from ...models.account import AccountORM
    subs = (await db.scalars(select(SubscriptionORM).join(AccountORM, AccountORM.account_id == SubscriptionORM.debit_account_id).where(
        SubscriptionORM.user_id == user_id, AccountORM.user_id == user_id,
        AccountORM.account_id.not_in(isolated_account_ids()),
        *([AccountORM.account_id == query.account_id] if query.account_id else [])))).all()
    for sub in subs:
        groups[(sub.debit_account_id, identity(sub.merchant_name))]['subscriptions'].append(sub)
    merchant_active = defaultdict(list)
    for sub in subs:
        if sub.status == 'ACTIVE':
            merchant_active[identity(sub.merchant_name)].append(sub)
    def evidence(transactions):
        return [transaction_view(tx, metadata.get(tx.tx_id)) for tx in transactions[:5]]

    items = []
    for (account, merchant_key), group in sorted(groups.items()):
        merchant = names.get(merchant_key, merchant_key)
        current, previous, relations = group['current'], group['previous'], group['subscriptions']
        active = [s for s in relations if s.status == 'ACTIVE']
        findings = []

        def finding(code, explanation, transactions=()):
            findings.append(dict(code=code, explanation=explanation, transactions=evidence(transactions)))

        if current and previous and current[0].amount_fen > previous[0].amount_fen:
            finding('charge_increase',
                    f'最近单笔实际扣费由 {money(previous[0].amount_fen)} 增至 {money(current[0].amount_fen)}，请核对合同价格。',
                    [previous[0], current[0]])
        ordered = sorted(current, key=lambda t: (aware(t.timestamp), t.tx_id))
        recent = {}
        for tx in ordered:
            last = recent.get(tx.amount_fen)
            if last and (aware(tx.timestamp) - aware(last.timestamp)).total_seconds() <= 300:
                finding('possible_duplicate', f'同账户同商户两笔 {money(tx.amount_fen)} 扣费在 5 分钟内发生。',
                        [last, tx])
                break
            recent[tx.amount_fen] = tx
        if len(merchant_active[merchant_key]) > 1:
            finding('multiple_active', '同商户存在多条活跃订阅关系，可能对应不同套餐或账户。')
        if not relations and current:
            finding('unlinked_charge', '这笔扣费未关联同账户同商户的订阅关系，请向商户核对扣费来源。',
                    current[:1])
        if len(relations) > 1:
            finding('ambiguous_link', '此组对应多条订阅关系，每笔扣费的具体订阅需要核对。')
        if len(relations) == 1 and relations[0].status == 'CANCELLED' and relations[0].cancelled_at:
            after = [t for t in current if aware(t.timestamp) > aware(relations[0].cancelled_at)]
            if after:
                finding('charge_after_cancellation', '取消记录之后仍有已完成扣费，请核对流水时间和商户合同。', after)
        last = (current or previous)
        if len(active) == 1 and last and active[0].currency == 'CNY' and active[0].amount_fen != last[0].amount_fen:
            finding('plan_differs',
                    f'当前计划金额 {money(active[0].amount_fen)} 与最近实际扣费 {money(last[0].amount_fen)} 不同。',
                    last[:1])
        items.append(dict(account_id=account, merchant=merchant,
                          subscription_ids=[s.subscription_id for s in relations],
                          active_subscription_ids=[s.subscription_id for s in active],
                          configured_monthly_fen=sum(s.amount_fen for s in active if s.currency == 'CNY' and s.billing_cycle == 'MONTHLY'),
                          current_fen=sum(t.amount_fen for t in current), previous_fen=sum(t.amount_fen for t in previous),
                          current_count=len(current), previous_count=len(previous),
                          flags=[item['code'] for item in findings], findings=findings,
                          explanations=[item['explanation'] for item in findings] or ['本期未触发订阅专项规则。'],
                          current_evidence=evidence(current), previous_evidence=evidence(previous)))
    items.sort(key=lambda item: (not bool(item['flags']), -item['current_fen'], item['merchant'], item['account_id']))
    return dict(as_of=b['as_of'], items=items, notices=[
        '实际扣费只统计所选账户内已完成的交易。消费类别不影响订阅核对。',
        '计划金额按当前订阅显示，实际扣费按所选账期及上期统计。标签只筛选实际扣费。',
        '按账户和商户关联扣费。同一商户有多个套餐时，可能无法确认是哪项订阅。',
        '本期和上期各展示最多 5 笔流水。取消订阅不会退回已扣款项。'])
