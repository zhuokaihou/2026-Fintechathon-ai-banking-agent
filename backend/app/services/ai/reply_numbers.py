"""Reply number grounding: key numbers in a model reply must appear in this turn's context.

This fact-checks the model's own output (amounts, percentages, card tails) against the tool
results and other context the model was given, and asks the model to rewrite when a number
has no basis. It never extracts intent or business fields from user input and never checks
model fields against the user's wording; that stays with structured semantic understanding
(see the nova-semantic-extraction skill).

Accepted bases for a reply number:
- a value in the context (tool results, task cards, user and system messages), also read as
  fen -> yuan and ratio -> percent, with rounding to the precision the reply wrote;
- a column total of a list in a tool result;
- the sum or difference of two amounts the reply itself already stated and grounded;
- the result of a formula written in the reply whose operands are grounded and whose
  arithmetic is correct ("10,000.00 - 25.00 = 9,975.00 元").
"""
from __future__ import annotations

import bisect
import json
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from . import debug_trace

RULE_ID = 'reply-numbers-v1'
MAX_REWRITES = 2

NUMBER_RULE = ('回复中的金额、比例、卡号尾号等数字必须照抄本轮工具结果或任务卡中的原值，不要自行改写、换算错位或估算；'
               '正文只写结果，不写计算过程。由多个数计算得出的数字（合计、差额、比例等），紧跟在该数字后面用〔计算：算式〕标注，'
               '例如“剩余 9,975.00 元〔计算：10,000.00 − 25.00 = 9,975.00〕。”，一条算式一个标注，标注里不要写句号或分号；'
               '标注只用于服务端核对，发给用户前会删除。工具结果里没有、也算不出的数字不要写。')
CALC_NOTE_RULE = '由多个数计算得出的数字，紧跟其后用〔计算：算式〕标注（发给用户前会删除），正文不写计算过程'

_NUM = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
_MONEY_PREFIX = re.compile(rf'¥\s*(?P<num>-?{_NUM})\s*(?P<mag>万|亿)?(?:\s*(?:元|块))?')
_MONEY_SUFFIX = re.compile(rf'(?<![\d.,¥])(?P<num>-?{_NUM})\s*(?P<mag>万|亿)?\s*(?P<unit>元|块钱|块|分)(?![钟期])')
_PERCENT = re.compile(rf'(?<![\d.,])(?P<num>-?{_NUM})\s*%')
_TAIL = re.compile(r'(?:尾号|末四位|\*{2,}|•{2,})\s*(?P<tail>\d{4})(?!\d)')
_OPERAND = rf'¥?\s*{_NUM}\s*(?:万|亿)?\s*(?:元|块|分)?\s*%?'
_OP = r'[+\-×xX*÷/]'
# 数字可以带正负号（浮亏 −440.95、盈利 +0.19%）：第一个数、运算符之后的数和等号后的结果前都允许出现。
_FORMULA = re.compile(rf'(?<![\d.,])[+\-]?(?:{_OPERAND})(?:\s*{_OP}\s*[+\-]?(?:{_OPERAND}))+\s*[=≈]\s*[+\-]?(?:{_OPERAND})')
_TOKEN = re.compile(rf'(?P<op>{_OP})|(?P<eq>[=≈])|(?P<operand>¥?\s*(?P<num>{_NUM})\s*(?P<mag>万|亿)?\s*(?P<unit>元|块|分)?\s*(?P<pct>%)?)')
_SOURCE_NUM = re.compile(rf'-?{_NUM}')
_BOUNDARY = re.compile(r'[。！？!?；;\n]')
_MONEY_KEYS = ('fen', 'amount', 'balance', 'price', 'limit', 'total', 'budget', 'used', 'remaining',
               'available', 'spent', 'cost', 'fee', 'income', 'expense', 'inflow', 'outflow', 'refund',
               'value', 'net', 'cash', 'held', 'receivable', 'assets')
_HUNDRED = Decimal(100)


def _normalize(text: str) -> str:
    text = unicodedata.normalize('NFKC', text)
    return text.replace('−', '-').replace('－', '-').replace('—', '-')


# Markdown 强调与行内代码标记（**加粗**、__加粗__、`代码`）会把“≈ **4.22%**”这样的算式拆断。
# 只去掉恰好成对的两个星号/下划线：三个以上的星号是卡号掩码（****3301），尾号识别要用。
_EMPHASIS = re.compile(r'(?<!\*)\*\*(?!\*)|(?<!_)__(?!_)|`')


def _plain(text: str) -> str:
    """核验用的纯文本：只用于识别数字和算式，不改动发给用户的回复。"""
    return _EMPHASIS.sub('', _normalize(text))


# 只要求写文字时，模型偶尔仍按原生格式“调用工具”（如 DeepSeek 的 <｜｜DSML｜｜ calls>、<｜tool▁calls▁begin｜>），
# 接口会把这段标记当成正文返回。它不是给用户看的内容：识别后让模型重写，仍有则去掉。
_TOOL_MARKUP = re.compile(r'<\s*/?\s*\|+\s*(?:DSML|tool[▁_]calls?[▁_](?:begin|end)|tool[▁_]call[▁_](?:begin|end)|tool[▁_]sep)\b'
                          r'[^>]*>')


def has_tool_markup(text: str) -> bool:
    return bool(_TOOL_MARKUP.search(unicodedata.normalize('NFKC', text)))


def strip_tool_markup(text: str) -> str:
    """去掉从第一个到最后一个工具调用标记之间的整段（含其中的参数），保留前后的正文。"""
    plain = unicodedata.normalize('NFKC', text)
    marks = list(_TOOL_MARKUP.finditer(plain))
    if not marks:
        return text
    return (plain[:marks[0].start()].rstrip() + '\n' + plain[marks[-1].end():].lstrip()).strip()


MARKUP_PROBLEM_KIND = 'markup'


# 计算过程只给核验器看：〔计算：…〕标注在发给用户前删除；仍写在正文里的算式只保留等号后的结果。
_CALC_NOTE = re.compile(r'[ \t]*[〔【]\s*计算\s*[:：][^〔〕【】\n]*[〕】]')
_RAW_SIGN = r'[+\-−－]?'
_RAW_OPERAND = rf'(?:\*\*)?{_RAW_SIGN}{_OPERAND}(?:\*\*)?'
# 第一个数前的 ** 不算进算式：整条加粗（**a ÷ b = c**）时保留开头的 **，替换后仍是 **c**。
_VISIBLE_FORMULA = re.compile(
    rf'(?<![\d.,]){_RAW_SIGN}{_OPERAND}(?:\*\*)?(?:\s*[+\-−－×xX*÷/]\s*{_RAW_OPERAND})+\s*[=≈＝]\s*'
    rf'(?P<result>{_RAW_OPERAND})')


def hide_calculations(text: str) -> str:
    """发给用户的文字：去掉计算标注，正文里的算式换成它的结果。核验在此之前、按含算式的原文进行。"""
    text = _CALC_NOTE.sub('', text)
    return _VISIBLE_FORMULA.sub(lambda match: match['result'].strip(), text)


def _open_calc_note(text: str) -> bool:
    """标注还没写完（流式分句时，标注里意外出现了句末标点）：先不推送，以免把半截标注发出去。"""
    return text.count('〔') + text.count('【') > text.count('〕') + text.count('】')


def _decimal(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace(',', ''))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _quantum(raw: str) -> Decimal:
    digits = raw.split('.', 1)[1] if '.' in raw else ''
    return Decimal(1).scaleb(-len(digits))


SOURCES = '本轮工具结果、任务卡或对话'


@dataclass(frozen=True)
class Problem:
    """一处没能核对一致的数字：只陈述是哪一类、哪个数字没对上，不推断正确值或出错原因。"""
    kind: str       # money / percent / tail / formula
    raw: str        # 回复中的数字或整条算式（原样）
    context: str    # 所在原句片段
    reason: str = 'unmatched'   # unmatched / formula_operand / formula_result / formula_unparsable
    subject: str = ''           # 算式里没对上的那个数字（原样）

    def line(self) -> str:
        where = f'“{self.context}”'
        if self.reason == 'tool_markup':
            return '- 回复中出现了工具调用标记：这一步只能用文字回答，不要调用任何工具（包括 finish_node）'
        if self.reason == 'formula_operand':
            return f'- 算式中的数字：{where}里的算式 {self.raw} 中，{self.subject} 未能与{SOURCES}中的数值对应'
        if self.reason == 'formula_result':
            return f'- 算式结果：{where}里的算式 {self.raw} 按其中所写的数字计算，与等号后的 {self.subject} 不一致'
        if self.reason == 'formula_unparsable':
            return f'- 算式格式：{where}里的 {self.raw} 无法按“数字 运算符 数字 = 结果”计算'
        label = {'money': '金额', 'percent': '比例', 'tail': '卡号尾号'}.get(self.kind, '数字')
        return f'- {label}：{where}中的 {self.raw} 未能与{SOURCES}中的数值对应'


@dataclass
class Pool:
    values: list[Decimal] = field(default_factory=list)   # sorted absolute values
    money: list[Decimal] = field(default_factory=list)    # sorted absolute amounts in yuan
    text: str = ''

    def has(self, value: Decimal, tolerance: Decimal) -> bool:
        return _near(self.values, abs(value), tolerance)

    def scaled(self, value: Decimal, tolerance: Decimal) -> bool:
        """value = amount × k or amount ÷ k for a small count k (AA shares, n payments, 12 months)."""
        # 10 is left out on purpose: a tenfold slip is the typical fen/yuan unit error.
        target = abs(value)
        return any(_near(self.money, target * k, tolerance * k) or _near(self.money, target / k, tolerance / k)
                   for k in (2, 3, 4, 5, 6, 7, 8, 9, 11, 12))



def _near(values: list[Decimal], target: Decimal, tolerance: Decimal) -> bool:
    index = bisect.bisect_left(values, target - tolerance)
    return index < len(values) and values[index] <= target + tolerance


def _walk(node, values: set, money: set, key: str = '') -> None:
    if isinstance(node, dict):
        for name, item in node.items():
            _walk(item, values, money, str(name))
    elif isinstance(node, list):
        for item in node:
            _walk(item, values, money, key)
        # Column totals and partial totals ("these 6 subscriptions", "the 3 equity funds"),
        # including nested amounts such as {"cost": {"fen": ...}}.
        columns: dict[str, list[Decimal]] = {}
        for row in (item for item in node if isinstance(item, dict)):
            for path, number in _leaves(row):
                columns.setdefault(path, []).append(number)
        for path, numbers in columns.items():
            _add(values, money, path, sum(numbers, Decimal(0)))
            # Partial sums are direct bases only: feeding them into sums/differences would make
            # almost any number reachable.
            for total in _partial_sums(numbers):
                _add(values, set(), path, total)
    elif _is_number(node):
        _add(values, money, key, Decimal(str(node)))
    elif isinstance(node, str):
        # Free-text numbers are direct bases only; amounts for sums/differences come from keyed fields.
        for value in _text_numbers(node):
            _add(values, set(), '', value)


def _partial_sums(numbers: list[Decimal]) -> set[Decimal]:
    """Sums of rows of one column: any rows for short lists, up to three rows for longer ones."""
    from itertools import combinations
    sums = {sum(numbers, Decimal(0))}
    if len(numbers) <= 12:
        reach = range(2, len(numbers))
    elif len(numbers) <= 30:
        reach = range(2, 4)
    else:
        return sums
    for size in reach:
        sums.update(sum(group, Decimal(0)) for group in combinations(numbers, size))
    return sums


def _leaves(row: dict, prefix: str = ''):
    for name, item in row.items():
        path = f'{prefix}.{name}' if prefix else str(name)
        if _is_number(item):
            yield path, Decimal(str(item))
        elif isinstance(item, dict):
            yield from _leaves(item, path)


def _text_numbers(text: str):
    text = _normalize(text)
    for match in _SOURCE_NUM.finditer(text):
        value = _decimal(match.group(0))
        if value is None:
            continue
        yield value
        unit = text[match.end():match.end() + 2].lstrip()[:1]
        if unit in ('万', '亿'):
            yield value * (Decimal(10000) if unit == '万' else Decimal(100000000))


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _add(values: set, money: set, key: str, value: Decimal) -> None:
    value = abs(value)
    values.add(value)
    if value == value.to_integral_value() and value >= 100:
        values.add(value / _HUNDRED)          # fen -> yuan
    if 0 < value <= 1:
        values.add(value * _HUNDRED)          # ratio -> percent
    lowered = key.lower()
    if lowered.endswith('_fen') or lowered.endswith('fen') and lowered.split('.')[-1] == 'fen':
        money.add(value / _HUNDRED)
    elif lowered and any(word in lowered for word in _MONEY_KEYS):
        money.add(value)


def _json_parts(text: str):
    """Every JSON value embedded in a context string (tool results are often prefixed)."""
    decoder, index = json.JSONDecoder(), 0
    while True:
        starts = [i for i in (text.find('{', index), text.find('[', index)) if i >= 0]
        if not starts:
            return
        start = min(starts)
        try:
            value, end = decoder.raw_decode(text, start)
        except ValueError:
            index = start + 1
            continue
        yield value
        index = end


def build_pool(messages: list[dict], extra: list = ()) -> Pool:
    """Numbers the model could read this turn. Its own earlier replies are not a basis."""
    values, money, texts = set(), set(), []
    for message in messages:
        if message.get('role') == 'assistant':
            continue
        content = message.get('content')
        if not isinstance(content, str):
            continue
        texts.append(content)
        _walk(content, values, money)
        if message.get('role') == 'user':
            # Amounts the user stated are a basis for derived amounts too (5 × 300, 20 ÷ 2).
            money.update(abs(value) for value in _text_numbers(content))
        for part in _json_parts(content):
            _walk(part, values, money)
    for item in extra:
        _walk(item, values, money)
        texts.append(json.dumps(item, ensure_ascii=False, default=str))
    values.add(Decimal(0))
    return Pool(sorted(values), sorted(money), _normalize('\n'.join(texts)))


def _amount(num: str, mag: str | None, unit: str | None) -> tuple[Decimal, Decimal] | None:
    value = _decimal(num)
    if value is None:
        return None
    quantum = _quantum(num)
    scale = Decimal(10000) if mag == '万' else Decimal(100000000) if mag == '亿' else Decimal(1)
    if unit == '分':
        scale /= _HUNDRED
    return value * scale, quantum * scale


def _context(text: str, start: int, end: int) -> str:
    return text[max(0, start - 12):min(len(text), end + 6)].replace('\n', ' ').strip()


class Checker:
    """Checks reply segments in order; formula results become a basis for later segments."""

    def __init__(self, pool: Pool):
        self.pool = pool
        self.derived: list[Decimal] = []
        # Amounts this reply already stated and grounded; only these may be added or subtracted.
        # Sums/differences over every context amount made almost any number reachable.
        self.mentioned: list[Decimal] = []
        self.accepted: list[tuple[str, str]] = []   # (number as written, basis) for diagnostics

    def _basis(self, value: Decimal, quantum: Decimal, money: bool) -> str | None:
        tolerance = quantum / 2
        if self.pool.has(value, tolerance):
            return 'context'
        if any(abs(abs(value) - item) <= tolerance for item in self.derived):
            return 'formula_result'
        if money and _pair(self.mentioned, abs(value), tolerance):
            return 'sum_or_difference'
        if money and self.pool.scaled(value, tolerance):
            return 'share_or_multiple'
        return None

    def _grounded(self, value: Decimal, quantum: Decimal, money: bool) -> bool:
        return self._basis(value, quantum, money) is not None

    def check(self, segment: str) -> list[Problem]:
        text = _plain(segment)
        problems, covered = [], []
        for match in _FORMULA.finditer(text):
            failure = self._formula(match.group(0))
            covered.append(match.span())
            if failure is None:
                self.accepted.append((match.group(0).strip(), 'formula'))
            else:
                problems.append(Problem('formula', match.group(0).strip(), _context(text, *match.span()),
                                        reason=failure[0], subject=failure[1]))
        taken = list(covered)

        def free(span) -> bool:
            return not any(span[0] < end and start < span[1] for start, end in taken)

        claims = []
        for pattern, kind in ((_MONEY_PREFIX, 'money'), (_MONEY_SUFFIX, 'money'), (_PERCENT, 'percent')):
            for match in pattern.finditer(text):
                if not free(match.span()):
                    continue
                taken.append(match.span())
                if kind == 'percent':
                    parsed = (_decimal(match['num']), _quantum(match['num']))
                    if parsed[0] is None:
                        continue
                else:
                    parsed = _amount(match['num'], match['mag'], match.groupdict().get('unit'))
                    if parsed is None:
                        continue
                claims.append((kind, match, parsed))
        # Direct bases first, so a difference may use amounts stated anywhere in the same sentence.
        pending = []
        for kind, match, parsed in claims:
            basis = self._basis(parsed[0], parsed[1], False)
            if basis is None:
                pending.append((kind, match, parsed))
                continue
            self.accepted.append((match.group(0).strip(), basis))
            if kind == 'money':
                self.mentioned.append(abs(parsed[0]))
        for kind, match, parsed in pending:
            basis = self._basis(parsed[0], parsed[1], kind == 'money')
            if basis is None:
                problems.append(Problem(kind, match.group(0).strip(), _context(text, *match.span())))
            else:
                self.accepted.append((match.group(0).strip(), basis))
                if kind == 'money':
                    self.mentioned.append(abs(parsed[0]))
        for match in _TAIL.finditer(text):
            if match['tail'] not in self.pool.text:
                problems.append(Problem('tail', match.group(0).strip(), _context(text, *match.span())))
        return problems

    def _formula(self, raw: str) -> tuple[str, str] | None:
        """None when the formula holds; otherwise (reason, the number that did not match)."""
        items, ops, result, after_eq = [], [], None, False
        # expect：下一个应当出现数字；此时出现的 “-”“+” 是正负号，不是加减法。
        expect, negative, signed = True, False, False
        unparsable = ('formula_unparsable', '')
        for token in _TOKEN.finditer(raw):
            if token['eq']:
                after_eq, expect, negative, signed = True, True, False, False
                continue
            if token['op']:
                if expect and token['op'] in '+-' and not signed:
                    negative, signed = token['op'] == '-', True
                    continue
                if expect:
                    return unparsable
                if not after_eq:
                    ops.append(token['op'])
                expect = True
                continue
            parsed = _amount(token['num'], token['mag'], token['unit'])
            if parsed is None:
                return unparsable
            value, quantum = parsed
            sign = -1 if negative else 1
            expect, negative, signed = False, False, False
            if token['pct']:
                value, quantum = value / _HUNDRED, quantum / _HUNDRED
            if after_eq:
                result = (sign * value, quantum, bool(token['pct']), token['operand'].strip())
                break
            # 依据按绝对值核对（负号不改变数字出处）；免查的小整数也按绝对值判断，负数不能借此绕过核对。
            constant = (not token['unit'] and not token['mag'] and not token['pct'] and '.' not in token['num']
                        and value <= 1000)   # counts and periods such as "÷ 3" or "× 12"
            grounded = (self._grounded(value * _HUNDRED, quantum * _HUNDRED, False) if token['pct']
                        else self._grounded(value, quantum, True))
            if not constant and not grounded:
                return 'formula_operand', token['operand'].strip()
            items.append(sign * value)
        if result is None or len(items) != len(ops) + 1:
            return unparsable
        computed = _evaluate(items, ops)
        if computed is None:
            return unparsable
        value, quantum, percent, written = result
        if abs(abs(computed) - abs(value)) > quantum / 2:
            return 'formula_result', written
        self.derived.append(abs(value * _HUNDRED if percent else value))
        return None


def _pair(values: list[Decimal], target: Decimal, tolerance: Decimal) -> bool:
    return any(abs(a + b - target) <= tolerance or abs(abs(a - b) - target) <= tolerance
               for i, a in enumerate(values) for b in values[i + 1:])


def _evaluate(items: list[Decimal], ops: list[str]) -> Decimal | None:
    values, pending = [items[0]], []
    try:
        for op, item in zip(ops, items[1:]):
            if op in '×xX*':
                values[-1] *= item
            elif op in '÷/':
                values[-1] /= item
            else:
                pending.append(op)
                values.append(item)
    except (InvalidOperation, ZeroDivisionError):
        return None
    total = values[0]
    for op, item in zip(pending, values[1:]):
        total = total + item if op == '+' else total - item
    return total


def _formula_results(text: str, checker: Checker) -> list[Decimal]:
    """这段文字里能通过核验的算式结果（先写“约 4.22%”、后面才给出算式时，前一句也以此为依据）。

    在副本上试算，不改动 checker；算式本身仍须数字有依据、结果算对。
    """
    scout = Checker(checker.pool)
    scout.derived, scout.mentioned = list(checker.derived), list(checker.mentioned)
    for segment in segments(text):
        scout.check(segment)
    return scout.derived[len(checker.derived):]


def _markup_problems(text: str) -> list[Problem]:
    return [Problem(MARKUP_PROBLEM_KIND, '工具调用标记', '', reason='tool_markup')] if has_tool_markup(text) else []


def check_text(text: str, pool: Pool, checker: Checker | None = None) -> list[Problem]:
    """回复里的数字核对；出现工具调用标记时另报一处问题，数字按去掉标记后的正文核对。"""
    markup = _markup_problems(text)
    if markup:
        text = strip_tool_markup(text)
    checker, problems = checker or Checker(pool), markup
    checker.derived.extend(_formula_results(text, checker))
    for segment in segments(text):
        problems.extend(checker.check(segment))
    return problems


def segments(text: str) -> list[str]:
    parts, start = [], 0
    for match in _BOUNDARY.finditer(text):
        parts.append(text[start:match.end()])
        start = match.end()
    if start < len(text):
        parts.append(text[start:])
    return parts


def correction(problems: list[Problem]) -> str:
    lines = '\n'.join(problem.line() for problem in problems[:12])
    return ('回复核验未通过：以下内容没能核对一致，不能发给用户：\n' + lines +
            '\n请自行核对这些数字的来源和计算后修正；' + CALC_NOTE_RULE + '；'
            '工具结果里没有、也算不出的数字不要写。请重新输出完整回复，不要提及这次核验。')


class SentenceGate:
    """Streams a reply sentence by sentence; a sentence is pushed only after its numbers pass.

    A sentence that does not pass yet holds the stream instead of failing at once: its number may
    rest on a formula written later in the reply. finish() checks the held rest as a whole.
    """

    def __init__(self, pool: Pool, on_delta):
        self.checker = Checker(pool)
        self.on_delta = on_delta
        self.total, self.pos = '', 0
        self.held = False

    async def feed(self, text: str) -> None:
        self.total += text
        while not self.held:
            match = _BOUNDARY.search(self.total, self.pos)
            if not match:
                return
            segment = self.total[self.pos:match.end()]
            # Check on a copy: a held sentence is re-checked in finish() together with the rest.
            trial = Checker(self.checker.pool)
            trial.derived, trial.mentioned = list(self.checker.derived), list(self.checker.mentioned)
            # 工具调用标记本身没有数字，必须单独拦下，否则会逐行推给前端。
            if has_tool_markup(segment) or _open_calc_note(segment) or trial.check(segment):
                self.held = True
                return
            self.checker.check(segment)
            await self.on_delta(hide_calculations(segment))
            self.pos = match.end()

    async def finish(self, text: str) -> list[Problem]:
        if text[:self.pos] != self.total[:self.pos]:
            # The final text differs from what streamed; check it whole. The caller's final-reply
            # reconciliation resets the client to the accepted text.
            return check_text(text, self.checker.pool)
        rest = text[self.pos:]
        found = check_text(rest, self.checker.pool, self.checker)
        if found:
            # 已推送的部分保留；含标记或数字没对上的剩余部分不推送，由调用方重写或去掉。
            return found
        if rest:
            await self.on_delta(hide_calculations(rest))
        return []


class ReplyNumbersUngrounded(Exception):
    def __init__(self, problems: list[Problem]):
        super().__init__('REPLY_NUMBERS_UNGROUNDED')
        self.problems = problems


def _audit(stage: str, attempts: int, problems: list[Problem], outcome: str) -> None:
    from ..audit.writer import emit
    emit(action='answer.number_check', phase='decision', outcome=outcome, domain='assistant',
         source_module='ai.reply_numbers',
         error_code='REPLY_NUMBERS_UNGROUNDED' if outcome == 'fallback' else None,
         # Audit facts are allowlisted: counts and kinds only, never the numbers or reply text.
         facts={'rule_id': RULE_ID, 'mode': stage, 'attempts': attempts, 'count': len(problems),
                'checks': sorted({problem.kind for problem in problems}),
                'reason_codes': sorted({problem.reason for problem in problems})})


async def generate_checked(client, messages: list[dict], *, max_tokens: int, on_delta=None,
                           extra_sources: list = (), stage: str = 'reply') -> str:
    """generate_text whose key numbers are grounded; rewrites up to MAX_REWRITES times.

    Only the first attempt streams, sentence by sentence after each passes. Rewrites are not
    streamed; the caller's final-reply reconciliation resets the client to the accepted text.
    When no attempt passes, the last attempt is returned with only its failing sentences removed
    (see redact); raises ReplyNumbersUngrounded when nothing but those sentences was written.
    """
    pool = build_pool(messages, list(extra_sources))
    attempt_messages, first_problems, problems = messages, [], []
    for attempt in range(MAX_REWRITES + 1):
        gate = SentenceGate(pool, on_delta) if attempt == 0 and on_delta is not None else None
        response = await client.generate_text(messages=attempt_messages, max_tokens=max_tokens,
                                              on_delta=gate.feed if gate else None)
        raw = response.data or ''
        text = raw.strip()
        checker = gate.checker if gate else Checker(pool)
        problems = await gate.finish(raw) if gate else check_text(text, pool, checker)
        debug_trace.record('reply_number_basis', {'stage': stage, 'attempt': attempt + 1,
                                                  'context_messages': len(messages),
                                                  'accepted': checker.accepted[:60]})
        if not problems:
            if attempt:
                _audit(stage, attempt + 1, first_problems, 'rewritten')
            return hide_calculations(text)
        first_problems = first_problems or problems
        debug_trace.record('reply_number_check', {'stage': stage, 'attempt': attempt + 1,
                                                  'problems': [problem.line() for problem in problems]})
        attempt_messages = [*messages, {'role': 'assistant', 'content': text},
                            {'role': 'system', 'content': correction(problems)}]
    # 重写用完仍不合格：先去掉工具调用标记，再只去掉数字没对上的句子，保留其余已核对的内容。
    body = strip_tool_markup(text)
    if not body.strip():
        from .llm import LLMError
        _audit(stage, MAX_REWRITES + 1, problems, 'fallback')
        raise LLMError('MODEL_RESPONSE_INVALID')
    kept = redact(body, pool)
    if kept is not None:
        _audit(stage, MAX_REWRITES + 1, problems, 'redacted')
        debug_trace.record('reply_number_redacted', {'stage': stage, 'removed': [p.line() for p in problems]})
        return hide_calculations(kept)
    _audit(stage, MAX_REWRITES + 1, problems, 'fallback')
    raise ReplyNumbersUngrounded(problems)


UNVERIFIED_NOTE = '（这里的数字没能核对一致，已省略，请以任务卡或业务页面为准。）'


def redact(text: str, pool: Pool) -> str | None:
    """去掉数字没能核对一致的句子，每处换成一句说明；表格里的行直接省略并在表后说明。

    去掉一句可能让后文失去依据（例如后文引用了它的算式结果），因此反复核验直到全文通过。
    除说明外没有剩下实际内容时返回 None，由调用方改用其他兜底。
    """
    parts = segments(text)
    removed: set[int] = set()
    for _ in range(len(parts) + 1):
        kept = [part for index, part in enumerate(parts) if index not in removed]
        checker = Checker(pool)
        checker.derived.extend(_formula_results(''.join(kept), checker))
        failing = {index for index, part in enumerate(parts)
                   if index not in removed and checker.check(part)}
        if not failing:
            break
        removed |= failing
    else:
        return None
    if not removed:
        return text
    out, table_dropped, last_note = [], False, False
    for index, part in enumerate(parts):
        if index not in removed:
            out.append(part)
            last_note = False
            continue
        if part.lstrip().startswith('|'):
            table_dropped = True
            continue
        if not last_note:
            out.append(UNVERIFIED_NOTE + ('\n' if part.endswith('\n') else ''))
            last_note = True
    body = ''.join(out).strip()
    if table_dropped:
        body += '\n\n' + UNVERIFIED_NOTE.strip('（）')
    if not body.replace(UNVERIFIED_NOTE, '').replace(UNVERIFIED_NOTE.strip('（）'), '').strip():
        return None
    return body
