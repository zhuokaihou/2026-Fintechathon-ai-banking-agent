"""模型提出的数值须能从本轮原文解析，不能从产品代码或历史回答借数字。"""
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from .nlu import amount_fen, UnderstandingError
from ...domain.time import utc_now
from .semantic_bindings import canonical_field

_NUMBER = r'(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万]+(?:点[零〇一二三四五六七八九]+)?)'


def _negated(message: str, start: int) -> bool:
    prefix = re.split(r'[，,；;。\n]|而是|但是|不过', message[:start])[-1]
    changes = list(re.finditer(r'改成|改为|改投', prefix))
    if changes and re.search(_NUMBER, prefix[:changes[-1].start()]):
        prefix = prefix[changes[-1].end():]
    return bool(re.search(r'不要|不想|不打算|不准备|不是|不再|别|不(?:投|买|申购|赎回|转)', prefix[-24:]))


def quoted_number(text: str) -> Decimal:
    """把单一原文金额或份额转换为精确数值；不接受范围和模糊量。"""
    raw = re.sub(r'(?:人民币|元|块钱|块|份|%)$', '', text.strip()).strip()
    if re.fullmatch(r'\d+(?:\.\d+)?[万千百]?', raw):
        multiplier = {'万': 10000, '千': 1000, '百': 100}.get(raw[-1], 1)
        return Decimal(raw[:-1] if multiplier != 1 else raw) * multiplier
    if raw in {'零', '〇'}:
        return Decimal(0)
    return Decimal(amount_fen(raw)) / 100


def explicit_numbers(message: str, unit: str = 'money') -> set[Decimal]:
    suffix = r'(?:万元|千元|百元|元|块钱|块|万|千)' if unit == 'money' else r'份' if unit == 'units' else r'%'
    import unicodedata
    # Chinese punctuation is a clause separator, never a thousands separator.
    # Also never join a product/card code (B017,100元) into a new amount.
    normalized = unicodedata.normalize('NFKC',message.replace('，','；'))
    normalized = re.sub(r'(?<![A-Za-z\d_.])[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?',lambda m:m[0].replace(',',''),normalized)
    values = set()
    for match in re.finditer(r'(?<![\d.])' + _NUMBER + r'\s*' + suffix, normalized):
        if _negated(normalized, match.start()):
            continue
        try:
            values.add(quoted_number(match.group()))
        except (ValueError, InvalidOperation, UnderstandingError):
            continue
    if unit == 'money':
        for match in re.finditer(
            r'(?:额度|限额|金额|预算|投入|投资|保留|预留|留|买入|申购|改成|改为|填|我有|总资产)'
            r'\s*(?:调到|降到|设为|改成|为|到|是)?\s*(' + _NUMBER + r')(?![\d.])', normalized):
            if _negated(normalized, match.start()):
                continue
            try:
                values.add(quoted_number(match[1]))
            except (ValueError, InvalidOperation, UnderstandingError):
                pass
    # 单独回答数值，允许由已选可信卡片提供字段语境；代码、日期和尾号不在此分支。
    if re.fullmatch(r'\s*' + _NUMBER + r'\s*', normalized):
        try:
            values.add(quoted_number(normalized))
        except (ValueError, InvalidOperation, UnderstandingError):
            pass
    if unit == 'percent':
        for match in re.finditer(r'百分之('+_NUMBER+r')',normalized):
            if not _negated(normalized,match.start()):
                try:values.add(quoted_number(match[1]))
                except (ValueError,InvalidOperation,UnderstandingError):pass
        for match in re.finditer(r'一半|半数|全部|所有',normalized):
            if not _negated(normalized,match.start()):values.add(Decimal(50 if match[0] in {'一半','半数'} else 100))
    return values


def require_value(value: str | None, message: str, *, unit: str = 'money') -> None:
    if value is None:
        return
    try:
        number = Decimal(value)
        if not number.is_finite() or number < 0 or number not in explicit_numbers(message, unit):
            raise ValueError('PARAMETER_NOT_GROUNDED')
    except InvalidOperation:
        raise ValueError('PARAMETER_NOT_GROUNDED') from None


def require_cash_role(field: str | None, value: str | None, message: str, previous_field: str | None = None,
                      ) -> str | None:
    """Keep the model's structured cash role, inheriting a focused role when omitted."""
    if value is not None:
        require_value(value, message)
    return canonical_field(field or previous_field)


def validate_wealth_parameters(intent: object, message: str, context: dict | None = None) -> None:
    """Validate numeric fields without model-supplied source excerpts."""
    for field in ('amount_fen', 'budget_fen', 'budget_min_fen', 'budget_max_fen', 'reserve_fen'):
        value = getattr(intent, field, None)
        if value is not None:
            require_value(str(Decimal(value) / 100), message)
    require_value(getattr(intent, 'units', None), message, unit='units')
    frame = getattr(intent, 'semantic', None)
    for patch in frame.patches if frame else []:
        if patch.op != 'set':
            continue
        values = []
        if patch.field in {'declared_assets', 'reserve_requirement'}:
            values = [patch.amount_fen]
        if patch.field == 'investment_budget':
            budget = patch.budget
            if budget.mode == 'fixed':
                values = [budget.amount_fen]
                previous = 'invest' if ((context or {}).get('last_question') or {}).get('field') == 'investment_budget' else None
                require_cash_role('invest', str(Decimal(budget.amount_fen) / 100), message, previous)
            elif budget.mode == 'range':
                values = [budget.min_fen, budget.max_fen]
        for value in values:
            require_value(str(Decimal(value) / 100), message)


def validate_tool_parameters(name: str, values: dict, message: str | None, results: list[dict] | None = None) -> None:
    """在副作用发生前验证模型新增的金额及情景假设。"""
    if name == 'project_cashflow':
        for reduction in values.get('reductions', []):
            labels = {'dining': '餐饮', 'shopping': '购物', 'transport': '交通',
                      'entertainment': '娱乐', 'education': '教育', 'other': '其他'}
            if labels[reduction['category']] not in (message or ''):
                raise ValueError('SCENARIO_NOT_GROUNDED')
            require_value(str(reduction['percent']), message or '', unit='percent')
        excluded = values.get('excluded_subscription_ids', [])
        if excluded:
            if not re.search(r'排除|不含|不计|(?:假设|如果).{0,12}取消', message or ''):
                raise ValueError('SCENARIO_NOT_GROUNDED')
            known = {}
            for entry in results or []:
                if entry['name'] not in {'list_subscriptions', 'get_subscription'} or entry['result'].get('error'):
                    continue
                data = entry['result'].get('data', {})
                for row in data.get('items', []) if entry['name'] == 'list_subscriptions' else [data]:
                    if row.get('subscription_id') and row.get('merchant_name'):
                        known[row['subscription_id']] = row['merchant_name']
            for key in excluded:
                if key not in known or not (key in (message or '') or known[key] in (message or '')):
                    raise ValueError('SCENARIO_NOT_GROUNDED')
        for event in values.get('one_off_events', []):
            if event['label'] not in (message or ''):
                raise ValueError('SCENARIO_NOT_GROUNDED')
            require_value(str(abs(Decimal(event['amount_fen']) / 100)), message or '')
            at = datetime.fromisoformat(event['at'].replace('Z', '+00:00'))
            if at.tzinfo is None:
                raise ValueError('SCENARIO_NOT_GROUNDED')
            day = at.astimezone(ZoneInfo('Asia/Shanghai')).date()
            today = utc_now().astimezone(ZoneInfo('Asia/Shanghai')).date()
            dates = [today + timedelta(days=offset) for word, offset in (('今天', 0), ('明天', 1), ('后天', 2))
                     if word in (message or '')]
            if day.isoformat() not in (message or '') and day not in dates:
                raise ValueError('SCENARIO_NOT_GROUNDED')
            direction = r'收入|工资|进账|到账|收款' if event['amount_fen'] > 0 else r'支出|消费|付款|转出|支付|花费'
            if not re.search(direction, message or ''):
                raise ValueError('SCENARIO_NOT_GROUNDED')
