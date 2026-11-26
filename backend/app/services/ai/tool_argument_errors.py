"""把工具参数校验失败的原因整理成模型能据此自行修正的说明。

只描述参数结构哪里不符合 Schema（字段路径、错误原因、该层允许的字段），
不回显模型提交的取值，避免号码等本人填写的内容出现在工具结果里。
"""
from __future__ import annotations

from typing import Any, get_args, get_origin

from pydantic import BaseModel, ValidationError

MAX_REPORTED_ERRORS = 6

_JSON_ERRORS = {
    'AMBIGUOUS_JSON': '参数 JSON 中有重复的键，每个键只能出现一次',
    'NON_FINITE_JSON': '参数 JSON 中有 NaN 或 Infinity，数字必须是有限值',
    'ARGUMENTS_TOO_LARGE': '参数过长，请只填写本次需要的字段',
    'ARGUMENTS_NOT_OBJECT': '参数必须是一个 JSON 对象',
}

_TYPE_HINTS = {
    'extra_forbidden': '不允许的字段',
    'missing': '缺少必填字段',
    'literal_error': '取值不在允许范围内',
    'enum': '取值不在允许范围内',
    'string_type': '应为字符串',
    'int_type': '应为整数',
    'int_parsing': '应为整数',
    'int_from_float': '应为整数，不能带小数',
    'float_type': '应为数字',
    'bool_type': '应为布尔值',
    'list_type': '应为数组',
    'dict_type': '应为对象',
    'model_type': '应为对象',
    'model_attributes_type': '应为对象',
    'datetime_type': '应为 ISO 8601 时间字符串',
    'datetime_parsing': '应为 ISO 8601 时间字符串',
    'datetime_from_date_parsing': '应为 ISO 8601 时间字符串',
    'date_type': '应为 YYYY-MM-DD 日期字符串',
    'date_parsing': '应为 YYYY-MM-DD 日期字符串',
    'date_from_datetime_parsing': '应为 YYYY-MM-DD 日期字符串',
    'time_type': '应为 HH:MM 时间字符串',
    'time_parsing': '应为 HH:MM 时间字符串',
    'string_too_short': '字符串过短',
    'string_too_long': '字符串过长',
    'string_pattern_mismatch': '格式不符合要求',
    'too_short': '元素数量过少',
    'too_long': '元素数量过多',
    'greater_than': '数值过小',
    'greater_than_equal': '数值过小',
    'less_than': '数值过大',
    'less_than_equal': '数值过大',
}


def _models_in(annotation: Any) -> list[type[BaseModel]]:
    """取出类型注解里包含的 Pydantic 模型（展开 Optional、Union、list 等）。"""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    if get_origin(annotation) is not None:
        found: list[type[BaseModel]] = []
        for argument in get_args(annotation):
            for model in _models_in(argument):
                if model not in found:
                    found.append(model)
        return found
    return []


def _model_at(root: type[BaseModel], path: tuple) -> type[BaseModel] | None:
    """沿字段路径找到所在层的模型；路径中的数组下标与联合类型标签会被跳过。"""
    current: list[type[BaseModel]] = [root]
    for part in path:
        if isinstance(part, int):
            continue
        nested = [model for candidate in current
                  if isinstance(part, str) and part in candidate.model_fields
                  for model in _models_in(candidate.model_fields[part].annotation)]
        if nested:
            current = nested
        elif not any(model.__name__ == part for model in current):
            # 联合类型的标签（如 TransferChanges）停留在当前层；其他无法识别的路径放弃推断。
            return None
    return current[0] if len(current) == 1 else None


def _describe(root: type[BaseModel], error: dict) -> str:
    loc = tuple(error.get('loc', ()))
    path = '.'.join(str(part) for part in loc) or '(参数根)'
    kind = error.get('type', '')
    reason = _TYPE_HINTS.get(kind) or str(error.get('msg', '取值不符合要求')).removeprefix('Value error, ')
    if kind in {'literal_error', 'enum', 'string_pattern_mismatch', 'too_long', 'too_short',
                'greater_than', 'greater_than_equal', 'less_than', 'less_than_equal'}:
        # 这些类型的 msg 只含约束（允许值、长度、格式），不含提交的取值，附上便于修正。
        reason = f"{reason}（{error.get('msg', '')}）"
    if kind == 'extra_forbidden':
        parent = _model_at(root, loc[:-1])
        if parent is not None:
            # 只由本人在卡上填写的号码字段对模型隐藏，提示里同样不列出。
            from .task_cards import USER_ONLY_FIELDS
            hidden = USER_ONLY_FIELDS.get(parent.__name__, frozenset())
            allowed = '、'.join(name for name in parent.model_fields if name not in hidden)
            reason += f"；这一层允许的字段：{allowed}"
            nested = [name for name, field in parent.model_fields.items()
                      if (inner := _models_in(field.annotation)) and isinstance(loc[-1], str)
                      and any(loc[-1] in model.model_fields for model in inner)]
            if nested:
                reason += f"；{loc[-1]} 应写在 {'或'.join(nested)} 之下"
    return f"{path}：{reason}"


def describe_invalid_arguments(root: type[BaseModel], error: Exception) -> str:
    """返回给模型的参数错误说明：逐条列出出错的字段路径和原因。"""
    if isinstance(error, ValidationError):
        problems = error.errors(include_url=False, include_input=False)
        lines = [_describe(root, item) for item in problems[:MAX_REPORTED_ERRORS]]
        if len(problems) > MAX_REPORTED_ERRORS:
            lines.append(f"另有 {len(problems) - MAX_REPORTED_ERRORS} 处错误未列出")
        detail = '；'.join(lines)
    else:
        detail = _JSON_ERRORS.get(str(error), '参数无法解析为合法 JSON 对象')
    return f"参数不符合工具 Schema，本次调用未执行。请按以下说明修正后重新调用：{detail}"
