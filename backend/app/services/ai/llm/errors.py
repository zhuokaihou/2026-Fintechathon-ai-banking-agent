"""模型错误只暴露稳定错误码，不携带响应正文、请求或凭据。

每个错误码归入一个类别，调用方按类别决定兜底方式：
- transient：临时故障（超时、网络、限流、服务端 5xx），可以稍后重试；
- invalid_output：模型输出不合规（格式无效、工具调用超限、被截断），可以告诉模型哪里不对后重新生成；
- context：上下文超过上限；
- unavailable：智能服务不可用（额度、认证、配置），重试无用；
- internal：其他异常。
"""

TRANSIENT_CODES = frozenset({'MODEL_TIMEOUT', 'MODEL_NETWORK_ERROR', 'MODEL_CLOSING', 'MODEL_HTTP_429'})
INVALID_OUTPUT_CODES = frozenset({'MODEL_RESPONSE_INVALID', 'MODEL_SCHEMA_INVALID', 'MODEL_OUTPUT_INCOMPLETE',
                                  'MODEL_RESPONSE_LIMIT'})
CONTEXT_CODES = frozenset({'MODEL_CONTEXT_LIMIT'})
UNAVAILABLE_CODES = frozenset({'MODEL_HTTP_401', 'MODEL_HTTP_402', 'MODEL_HTTP_403', 'MODEL_DISABLED',
                               'MODEL_CONFIGURATION_INVALID', 'MODEL_CONFIGURATION_MISSING',
                               'MODEL_CONFIGURATION_CHANGED'})


def error_category(code: str | None) -> str:
    code = code or ''
    if code in TRANSIENT_CODES or (code.startswith('MODEL_HTTP_5') and len(code) == len('MODEL_HTTP_500')):
        return 'transient'
    if code in INVALID_OUTPUT_CODES:
        return 'invalid_output'
    if code in CONTEXT_CODES:
        return 'context'
    if code in UNAVAILABLE_CODES:
        return 'unavailable'
    return 'internal'


def user_reason(code: str | None) -> str:
    """面向用户的一句原因说明，不含内部细节。"""
    category = error_category(code)
    if code == 'MODEL_HTTP_402':
        return '智能服务额度不足'
    if code in {'MODEL_HTTP_401', 'MODEL_HTTP_403'}:
        return '智能服务认证失败'
    if category == 'unavailable':
        return '智能服务暂未正确配置'
    if category == 'transient':
        return '模型服务暂时繁忙或网络不稳定'
    if category == 'invalid_output':
        return '模型这次的回复格式异常'
    if category == 'context':
        return '这轮涉及的内容过多，超出了模型能处理的范围'
    return '处理过程中出现异常'


class LLMError(ValueError):
    def __init__(self, code: str, *, finish_reason: str | None = None, detail: str | None = None) -> None:
        self.code = code
        self.finish_reason = finish_reason
        # 给模型看的纠正提示（如“一次最多 13 个工具调用”），不含模型输出原文或凭据。
        self.detail = detail
        super().__init__(code)

    @property
    def category(self) -> str:
        return error_category(self.code)
