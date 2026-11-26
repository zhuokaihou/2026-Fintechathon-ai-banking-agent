"""A narrow input gate with owner-scoped, allowlisted audit observations.

The chat caller must run NOVA's existing security checks first. Only a complete
off-topic verdict returns a scope guide. Every other valid verdict preserves the
existing input and business runtime. Model or framework errors never become a
semantic verdict, and no raw request or model explanation is retained here.
"""
import asyncio
import logging
import math
import os
from time import monotonic

from ...audit.writer import emit
from ..llm import get_mode, get_settings, llm
from .checker import POLICY_VERSION, StructuredScopeChecker
from .context import build_scope_input
from .contracts import ScopeCheckError, ScopeDecision, ScopeRequest

logger = logging.getLogger(__name__)
RULE_VERSION = 'minimal-scope-v0.1'

OFF_TOPIC_REPLY = (
    '这项请求属于NOVA目前服务范围之外的通用需求，这里暂时无法提供相应内容。'
    'NOVA可以协助处理账户、账单、转账、理财，以及日程和已接入店铺等事务。'
    '你想了解或办理哪方面的事情？'
)
CHECK_FAILED_REPLY = '这次暂时没能完成服务范围检查，请稍后重试。'

_adapter = None
_initialization_task: asyncio.Task | None = None
_initialization_error: str | bool = False

_FAILURES = frozenset({
    'SCOPE_CONFIGURATION_INVALID', 'SCOPE_ENGINE_UNAVAILABLE', 'SCOPE_MODEL_UNAVAILABLE',
    'SCOPE_CONTEXT_LIMIT', 'SCOPE_CHECK_FAILED', 'SCOPE_MODEL_FAILED',
    'SCOPE_TIMEOUT', 'SCOPE_TOTAL_TIMEOUT', 'SCOPE_CANCELLED',
    'SCOPE_ACTION_REPEATED', 'SCOPE_INVALID_OUTPUT', 'SCOPE_CLASSIFIER_FAILED',
    'SCOPE_ENGINE_FAILED', 'SCOPE_ACTION_NOT_EXECUTED', 'SCOPE_DECISION_MISSING',
    'SCOPE_RAIL_CONTRACT_MISMATCH', 'SCOPE_UNEXPECTED_RAIL', 'SCOPE_INPUT_CHANGED',
})


def enabled() -> bool:
    """Default off for direct Python use; deployments opt in explicitly."""
    value = os.getenv('NOVA_SCOPE_GUARD_ENABLED', 'false').strip().lower()
    if value not in {'true', 'false'}:
        raise ScopeCheckError('SCOPE_CONFIGURATION_INVALID')
    return value == 'true'


def _timeout() -> float:
    try:
        value = float(os.getenv('NOVA_SCOPE_GUARD_TIMEOUT_SECONDS', '40'))
        if not math.isfinite(value) or not 0.001 <= value <= 600:
            raise ValueError()
        return value
    except ValueError:
        raise ScopeCheckError('SCOPE_CONFIGURATION_INVALID') from None


async def _construct_adapter() -> None:
    global _adapter, _initialization_error
    try:
        # This affects this optional library only, not other application models.
        os.environ.setdefault('NEMO_GUARDRAILS_NO_USAGE_STATS', '1')
        from .nemo import NemoScopeAdapter
        _adapter = await asyncio.to_thread(NemoScopeAdapter, timeout=_timeout())
    except Exception:
        _initialization_error = 'SCOPE_ENGINE_UNAVAILABLE'
        # Do not expose import/provider exception text or credential-bearing config.
        logger.warning('NOVA scope guard unavailable: SCOPE_ENGINE_UNAVAILABLE')


async def initialize() -> None:
    """Warm one shared instance; a failure keeps other bank pages available.

    A cancelled caller does not start another concurrent initialization: the
    shared constructor task finishes independently. Request timeouts include
    waiting for this task, the adapter lock and the model check.
    """
    global _initialization_task, _initialization_error
    try:
        if not enabled():
            return
        _timeout()
    except ScopeCheckError:
        _initialization_error = 'SCOPE_CONFIGURATION_INVALID'
        logger.warning('NOVA scope guard unavailable: SCOPE_CONFIGURATION_INVALID')
        return
    if _adapter is not None or _initialization_error:
        return
    if _initialization_task is None:
        _initialization_task = asyncio.create_task(_construct_adapter(), name='nova-scope-initialize')
    await asyncio.shield(_initialization_task)


async def _get_adapter():
    if _adapter is None and not _initialization_error:
        await initialize()
    if _initialization_error or _adapter is None:
        raise ScopeCheckError(
            _initialization_error if isinstance(_initialization_error, str) else 'SCOPE_ENGINE_UNAVAILABLE')
    return _adapter


def _audit(context, *, started, decision, disposition, provider, model_name, error_code):
    """Exactly one observation in the existing trace, with no prose or payload."""
    emit(action='agent.scope_check', phase='decision',
         outcome='failed' if disposition == 'check_failed' else 'checked',
         domain='assistant', source_module='ai.scope_guard',
         subject_user_id=context.user_id, business_request_id=context.request_id,
         duration_ms=max(0, int((monotonic() - started) * 1000)), error_code=error_code,
         facts={'decision': disposition,
                'decision_type': decision.action if decision else 'unknown',
                'reason_code': decision.reason if decision else 'check_incomplete',
                'rule_id': 'nova-scope', 'rule_version': RULE_VERSION, 'policy_version': POLICY_VERSION,
                'provider': provider, 'model': model_name, 'enabled': True,
                'session_id': context.session_id, 'request_id': context.request_id})


def _reply(text: str, status: str) -> dict:
    # Scope guidance is not a security violation or a grounded business result.
    return {'reply': text, 'mode': 'model', 'tool_calls': [],
            'scope_guard': {'version': RULE_VERSION, 'status': status}}


async def check(message: str, history: list[dict], *, context, model=None) -> dict | None:
    """Return an early reply, a scope note, or None to hand the unchanged input to NOVA.

    带 reply 的结果表示本轮由护栏直接回复；只带 scope_note 的结果照常交给 NOVA，
    并把护栏的结构化判断（所问内容相关但未接入，或业务请求夹带超范围目标）交给后续节点与回复。
    """
    configuration_error = False
    try:
        if not enabled():
            return None
    except ScopeCheckError:
        configuration_error = True

    started = monotonic()
    decision = None
    disposition = 'check_failed'
    provider = model_name = 'unknown'
    error_code = None
    try:
        if configuration_error:
            raise ScopeCheckError('SCOPE_CONFIGURATION_INVALID')
        timeout = _timeout()
        # Include initialization, waiting for a single runtime and inference.
        async with asyncio.timeout(timeout):
            settings = get_settings()
            provider, model_name = settings.provider, settings.model
            if model is None and get_mode() != 'model':
                raise ScopeCheckError('SCOPE_MODEL_UNAVAILABLE')
            adapter = await _get_adapter()
            projection = build_scope_input(message, history, context)
            request = ScopeRequest(message=projection.pop('current_user_message'),
                history=projection.pop('conversation_data'), trusted_context=projection)
            # Resolve the actual registered metadata; no hard-coded keyword list.
            from .. import nova
            from ..capability_catalog import describe_capabilities
            catalog = describe_capabilities(set(nova.TOOL_REGISTRY))
            checker = StructuredScopeChecker(model if model is not None else llm,
                catalog, timeout=timeout)
            raw = await adapter.classify(request, checker.classify)
            decision = ScopeDecision.model_validate(raw.model_dump(), strict=True)
            if decision.action == 'guide' and decision.reason == 'off_topic':
                disposition = 'scope_guidance'
                return _reply(OFF_TOPIC_REPLY, 'off_topic')
            if decision.action == 'guide' and decision.reason == 'adjacent_unavailable':
                disposition = 'pass_with_note'
                return {'scope_note': {'reason': decision.reason, 'explanation': decision.explanation,
                                       'guidance_targets': list(decision.guidance_targets)}}
            if decision.action == 'partial' and decision.reason == 'mixed':
                # 夹带请求：业务部分照常办理，另一目标交给回复阶段说明范围，不代为完成。
                disposition = 'pass_with_note'
                return {'scope_note': {'reason': decision.reason,
                                       'allowed_goals': list(decision.allowed_goals),
                                       'explanation': decision.explanation,
                                       'guidance_targets': list(decision.guidance_targets)}}
            disposition = 'pass_original'
            return None
    except asyncio.CancelledError:
        error_code = 'SCOPE_CANCELLED'
        raise
    except TimeoutError:
        error_code = 'SCOPE_TOTAL_TIMEOUT'
        return _reply(CHECK_FAILED_REPLY, 'check_failed')
    except ScopeCheckError as error:
        error_code = error.code if error.code in _FAILURES else 'SCOPE_CHECK_FAILED'
        return _reply(CHECK_FAILED_REPLY, 'check_failed')
    except Exception:
        error_code = 'SCOPE_CHECK_FAILED'
        return _reply(CHECK_FAILED_REPLY, 'check_failed')
    finally:
        _audit(context, started=started, decision=decision, disposition=disposition,
               provider=provider, model_name=model_name, error_code=error_code)
