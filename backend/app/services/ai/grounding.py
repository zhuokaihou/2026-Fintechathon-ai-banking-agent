"""回答事实边界：模型仅选择证据顺序，业务正文由服务端生成。

证据绑定整份工具结果的内容指纹；对象、范围、币种和时间随正文一起展示。
不以数字集合匹配或模型自报置信度判断事实，不重试任何业务工具。
"""
import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal


MAX_ROWS = 10
PLAN_UNAVAILABLE_MESSAGE = '暂时无法生成办理计划，尚未执行任何业务操作。你可以重试，或在业务页面手动办理。'

WEALTH_SOURCES = {
    'get_wealth_assets': 'wealth_assets', 'get_wealth_returns': 'wealth_returns',
    'get_wealth_positions': 'wealth_positions', 'get_wealth_risk_assessment': 'wealth_risk_assessment',
    'search_wealth_products': 'wealth_product_candidates', 'get_wealth_product': 'wealth_product_detail',
    'compare_wealth_products': 'wealth_product_comparison',
}


def wealth_body(name: str, result: dict) -> list[str]:
    if result.get('data_kind') != WEALTH_SOURCES[name]:
        raise ValueError('INVALID_WEALTH_EVIDENCE')
    labels = {'available_cash': '可投资现金', 'positions_market_value': '持仓市值',
              'redemption_receivable': '在途赎回', 'total_assets': '总资产', 'market_value': '市值',
              'cost': '成本', 'unrealized_pnl': '浮动盈亏', 'period_pnl': '本期收益',
              'cumulative_pnl': '累计收益', 'realized_pnl': '已实现收益',
              'min_purchase': '起购金额', 'max_purchase': '申购上限'}
    def cash(row):
        return [label + '：' + money(row[key].get('fen')) + '。'
                for key, label in labels.items() if isinstance(row.get(key), dict)]
    lines = cash(result)
    for key, label in (('status', '银行状态'), ('risk_level', '风险等级'), ('expires_on', '有效期'),
                       ('period', '统计周期'), ('start_date', '开始日期'), ('end_date', '结束日期')):
        if result.get(key) is not None:
            lines.append(label + '：' + literal(result[key]) + '。')
    rows = result.get('positions', result.get('products', []))
    if isinstance(result.get('product'), dict):
        rows = [result['product']]
    for row in rows[:MAX_ROWS]:
        lines.append('产品：' + literal(row.get('product_name') or row.get('name') or row.get('product_id')) + '。')
        lines.extend(cash(row))
        lines.extend(cash(row.get('rules') or {}))
        for key, label in (('risk_level', '风险等级'), ('units', '持有份额'),
                           ('redeemable_units', '可赎回份额'), ('nav_date', '净值日期')):
            if row.get(key) is not None:
                lines.append(label + '：' + literal(row[key]) + '。')
    if result.get('has_more') or len(rows) > MAX_ROWS:
        lines.append('当前仅展示本批结果，可继续查询。')
    if result.get('valuation_complete') is False:
        lines.append('估值尚不完整，未知金额不能当作零。')
    return lines + ['数据来自模拟银行；历史表现不代表未来收益，交易须本人在卡片上核对。']

TOOL_LABELS = {
    'describe_bank_capabilities': 'BankAgent 业务能力',
    'get_current_time': '当前时间', 'get_financial_overview': '账户概览', 'verify_outgoing_transfer': '转账核验',
    'get_bill_analysis': '账单分析', 'list_transactions': '流水查询', 'get_transaction': '流水详情',
    'list_contacts': '联系人查询', 'search_contacts': '联系人查询',
    'list_cards': '卡片查询', 'get_card': '卡片详情', 'list_card_transactions': '用卡记录',

    'list_subscriptions': '订阅查询', 'get_subscription': '订阅详情',
    'list_scheduled_tasks': '定时任务查询', 'list_calendar_events': '日历查询', 'search_calendar_events': '日历搜索', 'get_calendar_event': '活动详情',
    'list_shop_products': '商品查询', 'get_shop_product': '商品报价',
    'list_shop_orders': '订单查询', 'get_shop_order': '订单详情',
    'get_subscription_insights': '订阅扣费核对', 'project_cashflow': '现金流情景',
    'list_recurring_records': '周期收支查询', 'get_budget_status': '预算查询',
    'list_forecast_reviews': '预测复盘', 'manage_task_card': '任务卡',
    'get_bill_catalog': '账单整理目录', 'list_bill_anomalies': '账单异常核对',
    'preview_bill_merchant_change': '商户变更预览',
}


def literal(value: object, limit: int = 300) -> str:
    """用户文本仅作为引用数据展示；禁止生成 Markdown 链接、图片或换行指令。"""
    from ..bank.nova_conversations import redact
    text = re.sub(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', ' ', redact(str(value)))
    text = text[:limit] + ('…' if len(text) > limit else '')
    text = re.sub(r'([\\`*_{}\[\]()<>#!|])', r'\\\1', text)
    return f'“{text}”'


def money(value: object, currency: str = 'CNY') -> str:
    """金额只接受整数分；未知不转成零，不使用二进制浮点换算。"""
    if value is None:
        return '尚未核实'
    if type(value) is not int:
        raise ValueError('INVALID_MONEY_EVIDENCE')
    if currency not in {'CNY', 'USD', 'EUR', 'HKD', 'JPY', 'GBP'}:
        return '币种尚未核实'
    return f'{Decimal(value) / 100:,.2f} {currency}'


def amounts(data: dict, fields: dict[str, str], currency: str = 'CNY') -> str:
    return '；'.join(f'{label}：{money(data[key], currency)}' for key, label in fields.items() if key in data)


def page_notice(data: dict, shown: int) -> str:
    total = data.get('total')
    text = f'本次查询范围内共 {total} 项。' if type(total) is int else '以下仅为本次返回记录。'
    if total == 0:
        text += '本次未找到匹配记录，不代表其他范围也没有。'
    if data.get('has_more') or len(data.get('items', [])) > shown:
        text += f'当前仅展示本页前 {shown} 项，可继续查询。'
    return text


def scope_text(value: dict) -> str:
    """显示业务范围，不把接口字段或内部标识带入用户正文。"""
    labels = {'date': '账期', 'start': '开始时间', 'end_exclusive': '结束时间（不含）',
              'keyword': '关键词', 'last_four': '卡片尾号', 'days': '预测天数',
              'min_price_fen': '最低单价', 'max_price_fen': '最高单价'}
    parts = []
    for key, label in labels.items():
        if value.get(key) is not None:
            parts.append(label + ' ' + (money(value[key]) if key.endswith('_fen') else literal(value[key])))
    if value.get('period') in {'month', 'year'}:
        parts.append('月度' if value['period'] == 'month' else '年度')
    if value.get('category'):
        category = {'dining': '餐饮', 'shopping': '购物', 'transport': '交通', 'entertainment': '娱乐',
                    'subscription': '订阅', 'education': '教育', 'other': '其他'}.get(value['category'])
        parts.append('分类 ' + (category or literal(value['category'])))
    for key, label in (('tag_id', '已应用标签筛选'), ('tx_ids', '已应用流水选择')):
        if value.get(key):
            parts.append(label)
    if value.get('status'):
        parts.append('状态筛选 ' + literal(value['status']))
    for reduction in value.get('reductions', []):
        parts.append('假设减少分类 ' + literal(reduction['category']) + f' {reduction["percent"]}%')
    if value.get('excluded_subscription_ids'):
        parts.append(f'假设排除 {len(value["excluded_subscription_ids"])} 项订阅（尚未取消）')
    for event in value.get('one_off_events', [])[:MAX_ROWS]:
        parts.append(f'临时假设 {literal(event["label"])}，{literal(event["at"])}，{money(event["amount_fen"])}')
    return '；'.join(parts)


def transaction_text(row: dict) -> str:
    kinds = {'purchase': '消费', 'subscription': '订阅扣费', 'refund': '退款',
             'salary': '工资收入', 'transfer_in': '转入', 'transfer_out': '转出'}
    text = (f'{literal(row.get("timestamp", "时间未提供"))}，'
            f'交易对方 {literal(row.get("merchant_name") or row.get("counterparty") or "未提供")}，'
            f'{kinds.get(row.get("type"), "交易")}金额 {money(row.get("amount_fen"))}；'
            '此工具仅返回本人已完成流水。')
    categories = {'dining':'餐饮','shopping':'购物','transport':'交通','entertainment':'娱乐',
                  'subscription':'订阅','education':'学习','other':'其他'}
    if row.get('category'):
        text += '分类：' + categories.get(row['category'], '其他') + '。'
    sources = {'transaction_override':'本人单笔修正','merchant_rule':'本人商户规则',
               'original_transaction':'关联原交易','original':'原始分类'}
    if row.get('category_source'):
        text += '分类依据：' + sources.get(row['category_source'], '原始分类') + '。'
    if row.get('suggested_category'):
        text += '待本人核对的分类建议：' + categories.get(row['suggested_category'], '其他') + '；' + literal(row.get('suggestion_reason') or '无进一步依据') + '。'
    text += '标签：' + ('、'.join(literal(t['name']) for t in row.get('tags', [])) or '无') + '。'
    if row.get('original_tx_id'):
        text += '退款已关联本人原交易，可继续查询原单。'
    elif row.get('type') == 'refund':
        text += '退款尚无唯一原单关联，不按名称或金额猜测。'
    if row.get('refund_tx_ids'):
        text += f'原单关联 {len(row["refund_tx_ids"])} 笔退款；' + amounts(row, {'refunded_fen':'已退款','refundable_fen':'剩余可退'}) + '。退款需商户处理。'
    if row.get('paired_tx_id'):
        text += '已核实为本人账户互转，并关联另一侧流水。'
    return text


def card_text(row: dict) -> str:
    status = {'ACTIVE': '正常', 'LOCKED': '已锁定', 'LOST': '已挂失', 'CANCELLED': '已注销'}
    suffix = re.sub(r'\D', '', str(row.get('card_number', '')))[-4:]
    title = f'卡片尾号 {suffix}' if len(suffix) == 4 else '本次返回卡片'
    text = (f'{title}，状态：{status.get(row.get("status"), "尚未核实")}；' + amounts(row, {
        'credit_limit_fen': '信用额度', 'available_credit_fen': '可用信用额度',
        'single_txn_limit_fen': '单笔交易限额', 'daily_txn_limit_fen': '单日交易限额',
        'credit_limit_cap_fen': '银行信用额度上限', 'used_credit_fen': '已用信用额度',
        'single_txn_cap_fen': '银行单笔上限', 'daily_txn_cap_fen': '银行单日上限',
    }) + '。信用额度不计入现金。')
    for key, label in (('online_enabled', '线上渠道'), ('atm_enabled', 'ATM渠道'),
                       ('overseas_enabled', '境外渠道'), ('contactless_enabled', '非接触渠道')):
        if type(row.get(key)) is bool:
            text += f'{label}：{"开启" if row[key] else "关闭"}；'
    for key, label in (('lost_reported_at', '挂失时间'), ('cancelled_at', '注销时间'), ('valid_thru', '有效期')):
        if row.get(key):
            text += f'{label} {literal(row[key])}。'
    return text


def subscription_text(row: dict) -> str:
    active = row.get('status') == 'ACTIVE'
    text = (f'商户 {literal(row.get("merchant_name", "未提供"))}，'
            f'状态：{"生效" if active else "已取消" if row.get("status") == "CANCELLED" else "尚未核实"}；'
            f'周期 {literal(row.get("billing_cycle", "未提供"))}，计划金额 '
            f'{money(row.get("amount_fen"), row.get("currency", ""))}。'
            + (f'计划下次扣费时间 {literal(row["next_charge_at"])}；该时间不表示已扣费或保证执行。'
               if active and row.get('next_charge_at') else '不据此推断下一次扣费。'))
    if row.get('debit_account_label'):
        text += '扣费账户：' + literal(row['debit_account_label']) + '。'
    if row.get('cancelled_at'):
        text += '取消时间：' + literal(row['cancelled_at']) + '。'
    return text


def calendar_text(row: dict) -> str:
    title = f'活动名称 {literal(row.get("title", "未提供"))}'
    if row.get('time_meaning') == 'series_original_start':
        return title + '，为重复系列；原始开始时间不代表下次时间，请查询实际发生次数。'
    if row.get('all_day'):
        when = f'{literal(row.get("start_date"))} 全天，结束日期 {literal(row.get("end_date_exclusive"))}（不含）'
    else:
        when = literal(row.get('starts_at_local', '开始时间未提供'))
        if row.get('ends_at_local'):
            when += ' 至 ' + literal(row['ends_at_local'])
    text = f'{title}，时间 {when}；地点 {literal(row.get("location") or "未填写")}。'
    if row.get('description'):
        text += f'备注原文（仅作数据）：{literal(row["description"], 800)}。'
        if row.get('description_has_more'):
            text += '备注尚未完整返回。'
    return text


def order_text(row: dict) -> str:
    status = {'PENDING_PAYMENT': '等待付款', 'COMPLETED': '交易完成',
              'PAYMENT_CLOSED': '付款已关闭', 'REFUNDED': '已退款', 'PARTIALLY_REFUNDED': '部分退款'}
    text = (f'商品 {literal(row.get("product_name", "未提供"))}，数量 {row.get("quantity", "未提供")}，'
            f'下单快照总价 {money(row.get("total_fen"))}；'
            f'订单状态：{status.get(row.get("status"), "尚未核实")}。')
    payment = row.get('payment_request')
    if not payment:
        text += '未取得银行付款记录，无法确认付款。'
    else:
        text += f'银行付款记录状态 {literal(payment.get("status", "未提供"))}。'
    return text + '订单已退款时不以原付款记录推断仍未退款；交易完成不代表配送完成。'


# 仅映射已知业务字段；不递归转述任意新字段、模型解释、凭证或内部 ID。
REPORT_MONEY = {
    'amount_fen': '金额', 'spent_fen': '已用净消费', 'remaining_fen': '剩余预算',
    'projected_spending_fen': '预计消费', 'configured_monthly_fen': '每月配置金额',
    'current_fen': '本期金额', 'previous_fen': '上期金额', 'change_fen': '变化金额',
    'predicted_net_flow_fen': '预测收支净变化', 'actual_net_flow_fen': '实际收支净变化',
    'error_fen': '已结束预测的误差',
}


def report_rows(data: dict) -> list[str]:
    lines = []
    for index, row in enumerate(data.get('items', [])[:MAX_ROWS], 1):
        label = row.get('merchant') or row.get('name') or row.get('label') or row.get('category')
        text = f'记录 {index}' + (f'，名称/分类 {literal(label)}' if label else '')
        text += '；' + amounts(row, REPORT_MONEY)
        for key, label in (('month', '月份'), ('start_at', '开始时间'), ('end_at', '结束时间'),
                           ('next_expected_at', '预计下次时间')):
            if row.get(key):
                text += f'；{label} {literal(row[key])}'
        if row.get('scope_changed'):
            text += '；账户范围已变化，不能与原预测直接比较'
        if row.get('complete') is False:
            text += '；预测尚未结束，不计算最终误差'
        for key, labels in (
            ('kind', {'income': '收入', 'expense': '支出'}),
            ('source', {'subscription': '银行订阅计划', 'manual': '手动计划', 'history': '历史估计', 'detected':'历史估计'}),
            ('frequency', {'WEEKLY': '每周', 'MONTHLY': '每月', 'QUARTERLY': '每季度', 'YEARLY': '每年'}),
            ('status', {'ACTIVE': '生效', 'CANCELLED': '已取消', 'ok': '正常', 'warning': '接近预算',
                        'exceeded': '已超预算', 'projected_exceeded': '预计超预算', 'disabled': '未启用'}),
        ):
            if row.get(key) in labels:
                text += '；' + labels[row[key]]
        if 'enabled' in row:
            text += '；' + ('纳入预测' if row['enabled'] else '未纳入预测')
        if type(row.get('sample_count')) is int:
            text += f'；历史依据 {row["sample_count"]} 笔'
        if 'warning_percent' in row:
            text += f'；预警阈值 {row["warning_percent"]}%'
        if row.get('projection_has_variable_baseline') is False:
            text += '；可变消费样本不足，预计消费仅为已知部分'
        if 'current_count' in row:
            text += f'；本期 {row["current_count"]} 笔，上期 {row.get("previous_count", 0)} 笔'
        for explanation in row.get('explanations', [])[:3]:
            text += '；核对说明：' + literal(explanation)
        lines.append(text + '。')
    return [page_notice(data, len(lines)), *lines]


def body(name: str, result: dict) -> list[str]:
    """按工具语义生成不可由模型改写的证据块。"""
    d = result.get('data', {})
    if name in WEALTH_SOURCES:
        return wealth_body(name, result)
    if name == 'list_payment_requests':
        return [page_notice(result, min(len(result['items']), MAX_ROWS)), *[
            '交易对方：' + literal(row.get('requester_name') or row.get('payer_name') or '未提供')
            + '；金额：' + money(row.get('amount_fen')) + '；状态：' + literal(row.get('status')) + '。'
            for row in result['items'][:MAX_ROWS]]]
    if name == 'describe_bank_capabilities':
        businesses = result.get('businesses')
        if result.get('data_kind') != 'service_catalog' or not isinstance(businesses, list):
            raise ValueError('INVALID_CAPABILITY_CATALOG')
        lines = [f'当前已接入 {len(businesses)} 类业务。']
        for item in businesses:
            queries = '、'.join(literal(entry['description']) for entry in item['queries']) or '暂无对话查询'
            operations = '、'.join(literal(entry['description']) for entry in item['operations']) or '暂无可由 Agent 发起的操作'
            lines.append(f'{literal(item["name"])}：可查询 {queries}；可办理 {operations}。')
        return lines
    if name not in {'get_current_time', 'manage_task_card'} and not isinstance(d, dict):
        raise ValueError('INVALID_EVIDENCE_SHAPE')
    if name == 'get_current_time':
        return [f'当前时间 {literal(result["local_time"])}，时区 {literal(result["timezone"])}。']
    if name == 'discuss_wealth_planning':
        if not result.get('trusted_reply'):
            raise ValueError('KNOWLEDGE_EVIDENCE_UNAVAILABLE')
        return [result['trusted_reply']]
    if name == 'get_financial_overview':
        lines = ['普通储蓄账户现金小计：' + amounts(d.get('totals', {}), {
            'balance_fen': '余额', 'available_fen': '可用现金', 'held_fen': '冻结金额'}) + '。']
        summary = d.get('asset_summary') or {}
        if summary:
            lines.append('当前授权资产范围：' + amounts(summary, {
                'cash_balance_fen': '现金余额', 'available_cash_fen': '可用现金',
                'positions_market_value_fen': '持仓市值', 'redemption_receivable_fen': '赎回应收',
                'total_assets_fen': '总资产'}) + '。')
            if summary.get('as_of'):
                lines.append('资产快照时间：' + literal(summary['as_of']) + '。')
            if not summary.get('valuation_complete', False):
                lines.append('估值尚不完整；未知总资产或市值不能当作零。')
        for row in d.get('accounts', [])[:MAX_ROWS]:
            suffix = re.sub(r'\D', '', str(row.get('card_number_masked', '')))[-4:]
            kind = '储蓄账户' if row.get('account_type') == 'savings' else '信用账户（不计现金）' if row.get('account_type') == 'credit' else '账户'
            lines.append(f'{kind}尾号 {suffix or "未提供"}；' + amounts(row, {
                'balance_fen': '余额', 'available_fen': '可用金额', 'held_fen': '冻结金额'}) + '。')
        return lines + ['现金小计与授权总资产范围可能不同；总资产不等于可支付现金，信用额度不是现金。']
    if name == 'get_bill_analysis':
        lines = ['本期统计：' + amounts(d.get('totals', {}), {
            'inflow_fen': '流入', 'outflow_fen': '流出', 'net_inflow_fen': '净流入',
            'consumption_fen': '消费', 'refund_fen': '退款', 'net_consumption_fen': '净消费',
            'transfer_in_fen': '转入', 'transfer_out_fen': '转出'}) + '。']
        if 'change_fen' in d:
            lines.append('与上期消费比较：' + money(d['change_fen']) + '。')
        for row in d.get('categories', [])[:MAX_ROWS]:
            lines.append(f'分类 {literal(row.get("label", row.get("category", "未提供")))}；' + amounts(row, {
                'amount_fen': '消费', 'net_amount_fen': '净消费', 'change_fen': '较上期变化'}) + '。')
        for row in d.get('change_explanation', {}).get('drivers', [])[:3]:
            lines.append(f'商户 {literal(row.get("merchant", "未提供"))}；' + amounts(row, {
                'current_fen': '本期消费', 'previous_fen': '上期消费', 'change_fen': '变化金额'}) + '。')
        for row in d.get('trend', [])[:12]:
            lines.append(f'趋势日期 {literal(row["date"])}，消费 {money(row["consumption_fen"])}。')
        if len(d.get('trend', [])) > 12:
            lines.append('趋势仅展示前12项，可继续查询。')
        pending = [a for a in d.get('anomalies', []) if a.get('review_status', 'pending') == 'pending']
        for row in pending[:3]:
            lines.append(f'待核对提示：{literal(row.get("title", "未提供"))}；原因 {literal(row.get("reason", "未提供"))}。')
        if 'anomalies_total' in d:
            lines.append('异常核对可继续分页查询；已标记正常或已处理的记录不列为待核对。')
        if d.get('partial'):
            lines.append('本期尚未结束，当前仅为截至查询时间的数据。')
        lines.append('分类和异常明细可能截断；异常提示需核对，不认定欺诈或永久一次性支出。')
        return lines
    if name == 'verify_outgoing_transfer':
        from .nova_tools import TransferVerificationEvidence
        d = TransferVerificationEvidence.model_validate(d).model_dump(mode='json')
        recipient = literal(d['recipient'])
        amount = money(d['amount_fen'])
        scope = '指定付款账户' if d['account_scope'] == 'selected' else '本人可查询付款账户'
        period = (f'北京时间 {d["start"] or "现有记录起"} 至 {d["end"] or "查询时点"}'
                  if d['start'] or d['end'] else '截至查询时点的可查询历史')
        lines = [f'{scope}，{period}。核验向 {recipient} 转出 {amount} 的记录。']
        if d['recipient_card_last4']:
            lines.append(f'收款卡尾号 {literal(d["recipient_card_last4"])}。')
        if d['ambiguous']:
            tails = '、'.join(literal(tail) for tail in d['candidate_card_tails'])
            if tails:
                lines.append(f'匹配记录的收款卡尾号：{tails}。')
            return lines + ['匹配记录无法归为同一收款人，请补充收款卡尾号、日期或付款账户后再查。']
        if d['legacy_name_only']:
            lines.append('匹配的早期流水仅记录收款人姓名，无法核实具体收款账户。')
        counts = d['counts']
        for key, label in (('completed', '已完成'), ('pending', '银行处理中'), ('failed', '失败'), ('cancelled', '已取消')):
            if key in counts:
                if type(counts[key]) is not int or counts[key] < 1:
                    raise ValueError('INVALID_TRANSFER_COUNT')
                lines.append(f'{label} {counts[key]} 笔。')
        return lines if counts else lines + ['在以上范围内未查到匹配记录。']
    if name in {'list_transactions', 'get_transaction'}:
        rows = d.get('items', []) if name == 'list_transactions' else [d]
        return ([page_notice(d, min(len(rows), MAX_ROWS))] if name == 'list_transactions' else []) + [
            transaction_text(row) for row in rows[:MAX_ROWS]]
    if name in {'list_contacts', 'search_contacts'}:
        rows = d.get('items', [])[:MAX_ROWS]
        return [page_notice(d, len(rows)), *[
            f'已保存联系人 {literal(row.get("contact_id") or "未提供")}，'
            f'姓名 {literal(row.get("name", "未提供"))}；备注名 {literal(row.get("nickname") or "未填写")}；'
            f'已知手机号 {literal(row.get("phone_masked") or "未提供")}；'
            f'已知卡号 {literal(row.get("card_masked") or "未提供")}。' for row in rows]]
    if name in {'list_cards', 'get_card'}:
        rows = d.get('items', []) if name == 'list_cards' else [d]
        return ([page_notice(d, min(len(rows), MAX_ROWS))] if name == 'list_cards' else []) + [card_text(row) for row in rows[:MAX_ROWS]]
    if name == 'list_card_transactions':
        suffix = re.sub(r'\D', '', str(d.get('card_number') or ''))[-4:]
        title = f'卡片尾号 {suffix}' if len(suffix) == 4 else '本卡'
        kind = {True: '已批准的', False: '被拒绝的'}.get((d.get('filters') or {}).get('approved'), '')
        lines = [f'{title}最近20笔用卡授权中，{kind}记录共 {int(d.get("total", 0))} 笔。']
        for row in d.get('items', [])[:MAX_ROWS]:
            lines.append(f'{literal(row.get("authorized_at", "时间未提供"))}，商户 {literal(row.get("merchant") or "未提供")}，'
                         f'金额 {money(row.get("amount_fen"))}，' +
                         ('已批准。' if row.get('approved') is True else f'被拒绝：{literal(row.get("message") or "原因未提供")}。'))
        return lines
    if name in {'list_subscriptions', 'get_subscription'}:
        rows = d.get('items', []) if name == 'list_subscriptions' else [d]
        lines = ([page_notice(d, min(len(rows), MAX_ROWS))] if name == 'list_subscriptions' else [])
        if d.get('summary'):
            lines.append('筛选后全部分页的生效、每月、人民币订阅预计月费：'
                         + money(d['summary'].get('monthly_commitment_fen')) + '，不等于实际扣款。')
        return lines + [subscription_text(row) for row in rows[:MAX_ROWS]]
    if name == 'list_scheduled_tasks':
        rows = d.get('items', [])
        lines = [f'定时任务共 {int(d.get("total", 0))} 项。']
        for row in rows[:MAX_ROWS]:
            kind = '定时转账' if row.get('task_type') == 'transfer' else '自定义任务'
            lock = f'，锁定 {money(row["lock_amount_fen"])}' if row.get('lock_amount_fen') else ''
            lines.append(f'{kind} {literal(row.get("description") or "未提供")}，执行时间 {literal(row.get("scheduled_at"))}（UTC），'
                         f'状态 {literal(row.get("status"))}{lock}。')
        return lines
    if name in {'list_calendar_events', 'search_calendar_events', 'get_calendar_event'}:
        rows = d.get('items', [])[:MAX_ROWS]
        lines = [page_notice(d, len(rows)), *[calendar_text(row) for row in rows]]
        if name == 'search_calendar_events' and d.get('total', 0) > 1:
            lines.append('存在多个匹配，请先选择具体活动。')
        return lines + ['以上为本人已保存日历；没有已保存安排不表示一定空闲。']
    if name in {'list_shop_products', 'get_shop_product'}:
        rows = d.get('items', []) if name == 'list_shop_products' else [d['product']]
        lines = ([page_notice(d, min(len(rows), MAX_ROWS))] if name == 'list_shop_products' else [])
        lines += [f'商品名称 {literal(row["name"])}；单价 {money(row["price_fen"])}。' for row in rows[:MAX_ROWS]]
        if name == 'get_shop_product':
            lines.append(f'{d["requested_quantity"]} 件报价 {money(d["estimated_total_fen"])}，未下单、未付款。')
        return lines + ['商品目录不证明库存、配送、营业时间或优惠。']
    if name in {'list_shop_orders', 'get_shop_order'}:
        rows = d.get('items', []) if name == 'list_shop_orders' else [d]
        return ([page_notice(d, min(len(rows), MAX_ROWS))] if name == 'list_shop_orders' else []) + [order_text(row) for row in rows[:MAX_ROWS]]
    if name == 'project_cashflow':
        return [amounts(d, {
            'opening_available_fen': '期初可用现金', 'planned_outflow_fen': '计划流出',
            'estimated_income_fen': '估计收入', 'estimated_variable_spending_fen': '估计可变消费',
            'baseline_end_fen': '基准期末估计', 'scenario_end_fen': '假设情景期末估计',
            'scenario_saving_fen': '假设情景差额'}) + '。',
            '这是只读估计，历史高低线不是置信区间；缺失项目不表示未来为零，情景差额不表示已节省或到账。']
    if name in {'get_budget_status', 'list_forecast_reviews', 'list_recurring_records', 'get_subscription_insights'}:
        return report_rows(d) + ['计划、历史估计和实际扣款分别核对；此查询不执行取消、扣费或资金操作。']
    if name == 'get_bill_catalog':
        lines = [page_notice(d, min(len(d['items']), MAX_ROWS))]
        for row in d['items'][:MAX_ROWS]:
            if d['section'] == 'merchant_history':
                lines.append('商户变更：' + literal(row.get('source_name') or '所选记录') + ' → ' + literal(row.get('target_name') or '所选商户')
                             + '；' + ('可尝试撤销（仍需核对最新范围）' if row['can_undo'] else '不可直接撤销') + '。')
            else:
                text = literal(row.get('name') or '所选商户')
                if 'aliases' in row:
                    text += '；别名：' + ('、'.join(literal(a) for a in row['aliases'][:10]) or '无')
                if 'transaction_count' in row:
                    text += f'；关联 {row["transaction_count"]} 笔流水'
                if row.get('category'):
                    from ..bank.nova_bills import CATEGORIES
                    text += '；分类规则：' + CATEGORIES[row['category']]
                lines.append(text + '。')
        return lines + [literal(n) for n in d.get('notices', [])]
    if name == 'list_bill_anomalies':
        statuses = {'pending':'待核对','normal':'正常','resolved':'已处理'}
        return [page_notice(d, min(len(d['items']), MAX_ROWS)), *[
            literal(r['title']) + '；依据：' + literal(r['reason']) + '；核对状态：' + statuses[r['review_status']]
            + '；备注：' + literal(r['review_note'] or '无') + '。' for r in d['items'][:MAX_ROWS]]]
    if name == 'preview_bill_merchant_change':
        if d['mode'] == 'merge':
            lines = [f'商户 {literal(d["source"])} → {literal(d["target"])}；移动 {d["transaction_count"]} 笔流水、{d["alias_count"]} 个别名。']
        else:
            lines = [f'商户 {literal(d["name"])} 共 {d["transaction_count"]} 笔流水；本次选择移动 {d["moving_count"]} 笔。',
                     *[transaction_text(r) for r in d.get('items', [])[:MAX_ROWS]], page_notice(d, min(len(d.get('items', [])),MAX_ROWS))]
        return lines + ['允许继续生成确认卡。' if d['allowed'] else '当前范围不允许此变更。', '此为只读预览，尚未修改。']
    if name in {'manage_task_card'}:
        text = result.get('trusted_reply') or result.get('reply')
        return [literal(line, 1500)[1:-1] for line in text.splitlines() if line.strip()] if text else [
            '请核对当前任务卡。交易确认与验证由本人完成。']
    raise ValueError('UNSUPPORTED_EVIDENCE_SOURCE')


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    tool: str
    source: str
    as_of: str | None
    content_hash: str
    text: str
    outcome: str

    def public(self) -> dict:
        return {key: getattr(self, key) for key in ('evidence_id', 'tool', 'source', 'as_of', 'content_hash', 'outcome')}


def evidence_for(index: int, item: dict) -> Evidence | None:
    if item.get('internal'):
        return None
    name, result = item['name'], item['result']
    # 内部调度步骤与历史记录读取不作为用户可见的业务证据。
    if name in {'declare_goal_plan', 'read_task_history',
                'inspect_active_tasks', 'inject_agent_tools', 'llm_finish_tool'}:
        return None
    title = TOOL_LABELS.get(name, '工具查询')
    digest = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    outcome = 'success'
    if str(result.get('error') or '').endswith('_NO_CHANGE'):
        # 目标已是所要的内容：没有实际改动，但不是失败；如实转述“无需修改”的说明。
        lines = [literal(result.get('message') or '内容已与要求一致，无需修改。')]
    elif result.get('error'):
        outcome = 'failed'
        clarification = {
            'MISSING_SELECTION': '请先选择具体对象或补充名称。',
            'MISSING_SHOP': '请指定鲜花店或蛋糕店。',
            'INVALID_ARGUMENTS': '查询条件未通过校验，请补充明确的对象和范围。',
            'TOOL_NOT_ALLOWED': '第一阶段尚未开放该操作，请到对应工作台办理。',
            'PARAMETER_NOT_GROUNDED': '参数缺少本轮原文依据，请明确产品、数值、单位或情景假设。',
        }.get(result['error'], '暂时无法查询，请稍后重试；未取得可核验结果。')
        if name == 'manage_task_card' and result.get('message') and result['error'] not in {
                'TOOL_NOT_ALLOWED', 'PARAMETER_NOT_GROUNDED'}:
            # 任务卡与银行业务规则的拒绝原样告知；卡片未因此改动。
            clarification = literal(result['message'])
        lines = [clarification]
    else:
        try:
            lines = body(name, result)
            if not lines or not any(lines):
                raise ValueError('EMPTY_EVIDENCE')
        except (KeyError, TypeError, ValueError, AttributeError):
            outcome = 'unavailable'
            lines = ['返回资料不完整，暂时无法提供可核验的结论；请在对应工作台核对。']
    scope = result.get('data') if isinstance(result.get('data'), dict) else {}
    prefix = []
    for key, label in (('query', '查询范围'), ('filters', '筛选条件'), ('month', '月份'),
                       ('start', '开始时间'), ('end_exclusive', '结束时间（不含）'), ('scenario', '情景假设')):
        if key in scope:
            # 范围只展示日期/分类等公开条件，内部对象 ID 不复述。
            value = scope[key]
            if isinstance(value, dict):
                if 'account_id' in value:
                    prefix.append('账户范围：仅指定账户。' if value['account_id'] else '账户范围：本人当前授权账户。')
                value = scope_text(value)
            if value:
                prefix.append(f'{label}：{value if isinstance(scope[key], dict) else literal(value)}。')
    kind = result.get('data_kind')
    if kind == 'simulated_bank' or name in {'manage_task_card'}:
        prefix.append('数据类型：模拟银行数据。')
    elif kind == 'simulated_merchant':
        prefix.append(f'数据类型：模拟店铺，店铺 {literal(result.get("shop_name", "未提供"))}。')
    elif kind == 'user_calendar':
        prefix.append('数据类型：本人日历。')
    at = result.get('as_of') or result.get('server_time_utc')
    if at:
        prefix.append(f'查询截止时间：{literal(at)}。')
    text = f'**{title}**\n' + '\n'.join(prefix + lines)
    return Evidence(f'E{index}-{digest[:12]}', name, str(result.get('source', name)), at, digest, text, outcome)


def collect(trace: list[dict]) -> list[Evidence]:
    # 同一工具、同一参数的重复查询只展示最后一次；最后一次失败不能退回旧成功结果。
    last = {}
    for i, item in enumerate(trace):
        if 'arguments' in item and not item['name'].startswith('manage_'):
            last[(item['name'], item['arguments'])] = i
    return [e for i, item in enumerate(trace)
            if last.get((item['name'], item.get('arguments')), i) == i
            and (e := evidence_for(i, item)) is not None]


def ground_reply(reply: dict, message: str, request_id: str | None = None) -> dict:
    """Render fresh server evidence before any HTTP/SSE output or history persistence."""
    reply = dict(reply)
    planning_unavailable = reply.pop('_planning_unavailable', False)
    try:
        evidence = collect(reply.get('tool_calls', []))
    except (KeyError, TypeError, ValueError, AttributeError):
        return {**reply, 'reply': '返回资料不完整，请在任务卡核对当前状态，避免重复提交。',
                'grounding': {'version': 'grounding-v1', 'status': 'partial',
                              'reason_codes': ['EVIDENCE_UNAVAILABLE'], 'sources': []}}
    text = '\n\n'.join(item.text for item in evidence)
    reasons = {'TOOL_FAILED' if item.outcome == 'failed' else 'EVIDENCE_UNAVAILABLE'
               for item in evidence if item.outcome != 'success'}
    graphs = reply.get('task_graphs') or []
    step_statuses = {node.get('status') for graph in graphs for node in graph.get('nodes') or []}
    reasons.update(code for step, code in (('failed', 'TASK_STEP_FAILED'), ('skipped', 'TASK_STEP_SKIPPED'))
                   if step in step_statuses)
    status = 'grounded' if evidence and not reasons else 'partial'
    labels = {'done': '已完成', 'waiting_user': '等待本人补填或确认', 'failed': '未能完成',
              'skipped': '前置步骤未完成，未执行', 'blocked': '等待前置步骤',
              'planned': '尚未执行', 'cancelled': '已取消'}
    lines = [f'步骤 {index}：{labels.get(node.get("status"), "状态待核对")}。'
             for graph in graphs
             for index, node in enumerate(graph.get('nodes') or [], 1)
             if not text or node.get('status') in {'failed', 'skipped'} or
             (node.get('status') == 'waiting_user' and not node.get('task_ids'))]
    if lines:
        text += ('\n\n' if text else '') + '\n'.join(lines)
    if not text:
        status = 'abstained'
        if planning_unavailable:
            reasons.add('PLAN_UNAVAILABLE')
            text = PLAN_UNAVAILABLE_MESSAGE
        else:
            reasons.add('NO_BUSINESS_EVIDENCE')
            text = ('当前为离线模式，请启用模型后重试此业务请求。' if reply.get('mode') == 'offline' else
                    '我是 NOVA，可以查询账户、账单、卡片、订阅和日历，或准备待本人核对的任务卡。请说明具体需求或查询范围。')
    return {**reply, 'reply': text, 'grounding': {'version': 'grounding-v1', 'status': status,
            'reason_codes': sorted(reasons), 'sources': [item.public() for item in evidence]}}


