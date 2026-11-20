"""整体配置目标的纯计算：比例换算、目标金额与当前持仓的差额动作、待处理敞口检查。"""
from ....integrations.wealth_authorization import WealthPolicyError
from decimal import Decimal
from decimal import ROUND_DOWN
from decimal import ROUND_UP
from decimal import InvalidOperation
from ....domain.wealth_limits import MAX_EXECUTION_ITEMS
from ....domain.wealth import units
from copy import deepcopy


def reject(message, code='INVALID_PORTFOLIO', status=422):
    raise WealthPolicyError(message, code, status)


def ratio(value):
    try:
        result = Decimal(value)
        if not isinstance(value, str) or not result.is_finite() or not 0 <= result <= 1:
            raise ValueError()
        return result
    except (InvalidOperation, ValueError, TypeError):
        reject('整体比例须为0至1的十进制字符串')


def execution_targets(plan,snapshot,payment_account_id=None):
    """Adapt canonical A references to B execution; never select another payer.

    A's selected_positions contain references/ratios, while advised_positions
    contain authoritative integer targets. A unique authorized debit account
    is unambiguous; multiple accounts require an explicit payment choice.
    Existing multi-account holdings are preserved for increases/maintenance.
    A reduction across multiple accounts requires an explicit distribution.
    """
    if plan['selected_positions'] and all('account_id' in p and 'target_fen' in p for p in plan['selected_positions']):
        return plan,None # compatible already-bound legacy provider
    chosen={(p['product_id'],p['product_version']) for p in plan['selected_positions']}
    missing=[p for p in plan.get('advised_positions',[]) if
        (p['product_id'],p['product_version']) not in chosen and p['target_fen']!=p.get('current_fen',0)
        and not ('PLANNING_CASH_BUDGET_V1' in plan.get('reasons',[]) and p.get('account_ids'))]
    if missing:
        reject('方案中还有未纳入已校验选择的建议产品。请先在推荐结果中勾选需要的产品，点击“校验所选产品与比例”，再准备差额；尚未下单或占款。',
               'PORTFOLIO_SELECTION_REQUIRED',409)
    accounts={a['account_id']:a for a in snapshot['accounts'] if a['account_type']!='credit'}
    if payment_account_id is not None and payment_account_id not in accounts:
        reject('付款账户不属于当前授权范围','ACCOUNT_CONTEXT_MISMATCH',409)
    payer=payment_account_id or (next(iter(accounts)) if len(accounts)==1 else None)
    advice={(p['product_id'],p['product_version']):p for p in plan.get('advised_positions',[])}
    if len(advice)!=len(plan.get('advised_positions',[])):reject('目标资料重复','INVALID_PORTFOLIO',409)
    references={(p['product_id'],p['product_version']):p for p in plan['selected_positions']}
    if len(references)!=len(plan['selected_positions']):reject('重复具体产品','INVALID_PORTFOLIO',409)
    # Existing holding targets are part of the whole-asset proposal, not new
    # purchase intent. They remain subject to ordinary exit/lot permissions.
    for key,p in advice.items():
        if p.get('account_ids') and key not in references:
            references[key]={'product_id':key[0],'product_version':key[1],'share_class':p['share_class'],
                'target_ratio_total':format(Decimal(p['target_fen'])/Decimal(snapshot['basis_fen']),'f')}
    rows=[]
    for key,ref in references.items():
        detail=advice.get(key)
        if not detail or type(detail.get('target_fen')) is not int or type(detail.get('disclosure_version')) is not int:
            reject('缺少A返回的具体目标或披露版本','PORTFOLIO_TARGET_DETAIL_MISSING',409)
        target=detail['target_fen']
        if abs(Decimal(snapshot['basis_fen'])*ratio(ref['target_ratio_total'])-target)>1:
            reject('A目标金额与引用比例不一致','INVALID_PORTFOLIO',409)
        held=[p for p in snapshot['positions'] if (p['product_id'],p['product_version'])==key]
        if any(p['market_value_fen'] is None for p in held):reject('持仓估值缺失','VALUATION_INCOMPLETE',409)
        total=sum(p['market_value_fen'] for p in held)
        allocations={p['account_id']:p['market_value_fen'] for p in held}
        if target>=total:
            if target>total:
                if payer is None:reject('请选择本次付款账户；不会跨账户自动付款','PAYMENT_ACCOUNT_REQUIRED',409)
                allocations[payer]=allocations.get(payer,0)+target-total
            elif not allocations:
                # Retain a zero target so its actual risk is still checked.
                if payer is None:reject('请选择本次付款账户','PAYMENT_ACCOUNT_REQUIRED',409)
                allocations[payer]=0
        elif len(held)==1:allocations={held[0]['account_id']:target}
        elif 'PLANNING_INCREMENTAL_V2' in plan.get('reasons',[]):
            from ....domain.wealth_incremental_planning import apportion
            ordered=sorted(held,key=lambda p:p['account_id'])
            sold=apportion(total-target,[p['market_value_fen'] for p in ordered])
            allocations={p['account_id']:p['market_value_fen']-cut for p,cut in zip(ordered,sold)}
        else:reject('同产品跨账户减持需要明确账户分配，不能自动卖出','ACCOUNT_ALLOCATION_REQUIRED',409)
        for account_id,value in allocations.items():
            rows.append({**ref,'account_id':account_id,'target_fen':value,'target_ratio_total':format(Decimal(value)/Decimal(snapshot['basis_fen']),'f'),
                'family_id':detail['family_id'],'bucket':detail['bucket'],'name':detail['name'],'disclosure_version':detail['disclosure_version']})
    mapped=deepcopy(plan);mapped['selected_positions']=rows
    return mapped,payer


def difference_actions(plan, snapshot):
    """Deterministic execution arithmetic only; A decides the target weights.

Unmentioned existing positions are retained, never silently sold. Every planned
position binds a payment account; reading a scope grants no transfer authority.
"""
    basis = snapshot.get('basis_fen')
    if not snapshot.get('valuation_complete') or type(basis) is not int or basis <= 0:
        reject('资产估值不完整，不能准备整体交易', 'VALUATION_INCOMPLETE', 409)
    if plan.get('basis_fen') != basis or plan.get('missing_fields'):
        reject('整体方案的资产基准或数据已失效', 'STALE_SNAPSHOT', 409)
    accounts = {a['account_id']: a for a in snapshot['accounts'] if a['account_type'] != 'credit'}
    positions = {(p['account_id'], p['product_id'], p['product_version']): p for p in snapshot['positions']}
    if len(positions) != len(snapshot['positions']):
        reject('快照必须按账户和产品版本聚合持仓')
    targets, seen_families, actions = {}, {}, []
    for item in plan['selected_positions']:
        key = (item['account_id'], item['product_id'], item['product_version'])
        if key in targets or item['family_id'] in seen_families and seen_families[item['family_id']]!=item['product_id']:
            reject('同一家族只能选择一种具体份额')
        if item['account_id'] not in accounts:
            reject('付款账户不属于当前授权资产范围', 'ACCOUNT_CONTEXT_MISMATCH', 409)
        target = item['target_fen']
        if type(target) is not int or abs(Decimal(basis)*ratio(item['target_ratio_total'])-target)>1:
            reject('目标金额与整体比例不一致')
        targets[key] = item
        seen_families[item['family_id']]=item['product_id']
        current = positions.get(key)
        current_fen = current['market_value_fen'] if current else 0
        if current_fen is None:
            reject('持仓缺少可信估值', 'VALUATION_INCOMPLETE', 409)
        delta = target - current_fen
        if delta == 0:
            continue
        action = {**item, 'current_fen': current_fen, 'difference_fen': delta,
                  'direction': 'purchase' if delta > 0 else 'redeem',
                  'amount_fen': delta if delta > 0 else 0, 'units': '0.0000', 'status': 'READY'}
        if delta < 0:
            if current is None or not current.get('nav'):
                reject('缺少可信净值，不能换算赎回份额', 'NAV_UNAVAILABLE', 409)
            count = units(current['units']) if target == 0 else (Decimal(-delta) / 100 / Decimal(current['nav'])).quantize(Decimal('0.0001'), rounding=ROUND_UP if 'PLANNING_INCREMENTAL_V2' in plan.get('reasons',[]) else ROUND_DOWN)
            if count <= 0 or count > units(current['redeemable_units'], positive=False):
                reject('所需减持超过可赎份额；请修订目标，不能自动缩小赎回', 'INSUFFICIENT_REDEEMABLE_UNITS', 409)
            action['units'] = format(count, '.4f')
        actions.append(action)
    retained = sum(p['market_value_fen'] for key, p in positions.items() if key not in targets)
    residual = plan['cash_residual_fen']
    if type(residual) is not int or residual < 0:
        reject('保留现金必须为非负整数分')
    if sum(i['target_fen'] for i in targets.values()) + retained + residual + snapshot['receivable_fen'] != basis:
        reject('目标、保留持仓、现金和应收须与整体资产一致；不能把旧仓再加在100%目标之外')
    buckets = plan['buckets']
    if {b['bucket'] for b in buckets} != {'cash_management', 'stable', 'growth'} or len(buckets) != 3:
        reject('整体目标必须包含三个板块')
    for bucket in buckets:
        if not ratio(bucket['min_ratio']) <= ratio(bucket['target_ratio']) <= ratio(bucket['max_ratio']):
            reject('板块比例不在A校验区间内')
        target = sum(i['target_fen'] for i in targets.values() if i['bucket'] == bucket['bucket'])
        target += sum(p['market_value_fen'] for key, p in positions.items() if key not in targets and p['bucket'] == bucket['bucket'])
        if bucket['bucket'] == 'cash_management':
            target += residual + snapshot['receivable_fen']
        if bucket['target_fen'] != target or abs(Decimal(basis) * ratio(bucket['target_ratio']) - target) > 1:
            reject('板块汇总与已校验的整体目标不一致')
    if len(actions) > MAX_EXECUTION_ITEMS:
        reject('执行集合超出当前接口容量；不会拆分本人授权')
    sells = [a for a in actions if a['direction'] == 'redeem']
    for action in actions:
        if sells and action['direction'] == 'purchase':
            action['status'] = 'WAITING_SETTLEMENT_AND_REREAD_CASH'
    if not sells:
        for account_id, account in accounts.items():
            required = sum(a['amount_fen'] for a in actions if a['account_id'] == account_id)
            if required > account['available_fen']:
                held=account.get('held_fen')
                occupancy=f"，其中已有占款 ¥{held/100:.2f}" if held is not None else ''
                reject(f"付款账户当前可用 ¥{account['available_fen']/100:.2f}{occupancy}；本次需支付 ¥{required/100:.2f}，还差 ¥{(required-account['available_fen'])/100:.2f}。请降低配置目标或等待原委托资金实际可用后重新规划；不会使用其他账户或尚未到账资金支付",
                       'INSUFFICIENT_AVAILABLE_FUNDS', 409)
    return actions


def require_no_pending_target_exposure(plan, orders):
    """Unrelated legacy orders consume available cash, not a global workspace lock.

    A pending price/receipt cannot be treated as a zero holding of the same
    product. Keep that specific target blocked until its original order resolves.
    Compare concrete code across versions; never guess its future NAV or units.
    """
    targets={p['product_id'] for p in plan['selected_positions']}
    conflicts=[]
    for order in orders:
        # PENDING_CASH has already reduced units and recorded a receivable in
        # bank.assets; it must not freeze a new target or be spent as cash.
        if order['status'] not in {'ACCEPTED','PENDING_PRICING'}:continue
        version=order.get('version_id')
        if not isinstance(version,str) or ':' not in version:
            if targets:
                reject('付款账户的旧委托资料暂不完整，请先刷新银行事实再准备预览；不会忽略已有占款',
                    'PENDING_ORDER_IDENTITY_UNAVAILABLE',409)
            continue
        code=version.rsplit(':',1)[0]
        if code in targets:conflicts.append(code)
    if conflicts:
        codes='、'.join(sorted(set(conflicts)))
        reject(f'所选产品 {codes} 仍有 {len(conflicts)} 笔旧委托待处理，暂不能按当前持仓重复计算这些产品的配置差额。请等待原委托完成后重新规划，或改选其他产品并使用当前可用现金；原委托和占款保持不变',
            'PENDING_PRODUCT_EXPOSURE',409)
