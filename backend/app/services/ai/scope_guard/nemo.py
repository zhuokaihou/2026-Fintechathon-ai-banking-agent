"""Strict, input-only NeMo wrapper using only public LLMRails extension APIs.

The application supplies the classifier. NeMo never owns NOVA's business loop,
model credentials, tools, or interpretation of ScopeDecision. One adapter's
checks are serialized because LLMRails maintains shared mutable runtime and
explanation state. Explicit per-request state avoids implicit history caching.
"""
from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from pydantic import ValidationError

from .contracts import ScopeCheckError, ScopeDecision, ScopeRequest

Classifier = Callable[[ScopeRequest], Awaitable[ScopeDecision]]

_YAML = '''
models: []
rails:
  input:
    flows:
      - nova scope check
'''
_COLANG = '''
define flow nova scope check
  $allowed = execute nova_scope_check
  if not $allowed
    bot refuse to respond
    stop
'''


@dataclass
class _CallState:
    request: ScopeRequest
    callback: Classifier
    calls: int = 0
    decision: ScopeDecision | None = None
    error: ScopeCheckError | None = None


def _validated_decision(raw: Any) -> ScopeDecision:
    """Validate data, including instances built via model_construct()."""
    if isinstance(raw, str):
        return ScopeDecision.model_validate_json(raw, strict=True)
    if isinstance(raw, ScopeDecision):
        raw = raw.model_dump()
    return ScopeDecision.model_validate(raw, strict=True)


def _respond_early(decision: ScopeDecision) -> bool:
    # Only a clear whole-request off-topic result stops the input rail.
    return decision.action == 'guide' and decision.reason == 'off_topic'


def _suppress_payload_logging() -> None:
    """NeMo event logs include user text; keep them out of application logs.

    Ancestor logger levels do not override an explicitly configured child, so
    silence both this namespace and already-created child loggers. Future
    ordinary child loggers inherit this level. NOVA emits its own payload-free
    failure codes and audit metadata through its separate application logger.
    """
    namespace = 'nemoguardrails'
    level = logging.CRITICAL + 1
    logging.getLogger(namespace).setLevel(level)
    for name, logger in list(logging.Logger.manager.loggerDict.items()):
        if name.startswith(namespace + '.') and isinstance(logger, logging.Logger):
            logger.setLevel(level)


class NemoScopeAdapter:
    """Construct once during startup, then await classify for each request.

    Construction is synchronous, imports NeMo and builds its Colang 1 runtime.
    No main LLM, embeddings examples, knowledge base, dialog rail, output rail,
    or tools are configured. No private NeMo state is read or modified.
    """

    def __init__(self, *, timeout: float = 35):
        _suppress_payload_logging()
        from nemoguardrails import RailsConfig
        # Use the concrete public class, independent of the optional top-level
        # NEMO_GUARDRAILS_IORAILS_ENGINE alias environment setting.
        from nemoguardrails.rails.llm.llmrails import LLMRails
        from nemoguardrails.actions import action
        from nemoguardrails.rails.llm.options import GenerationResponse

        self.timeout = timeout
        self._lock = asyncio.Lock()
        self._call_state: ContextVar[_CallState | None] = ContextVar(
            f'nova_scope_request_{id(self)}', default=None)
        self._generation_response = GenerationResponse
        config = RailsConfig.from_content(yaml_content=_YAML, colang_content=_COLANG)
        self._rails = LLMRails(config)
        # Imports and construction can create explicitly levelled child loggers.
        _suppress_payload_logging()

        @action(is_system_action=True, name='nova_scope_check')
        async def nova_scope_check():
            state = self._call_state.get()
            if state is None:
                # No result will be fabricated if the action has no active request.
                return False
            state.calls += 1
            if state.calls != 1:
                state.error = ScopeCheckError('SCOPE_ACTION_REPEATED')
                return False
            try:
                raw = await state.callback(state.request)
                state.decision = _validated_decision(raw)
            except asyncio.CancelledError:
                raise
            except ScopeCheckError as error:
                state.error = error
                return False
            except (ValidationError, TypeError, ValueError):
                state.error = ScopeCheckError('SCOPE_INVALID_OUTPUT')
                return False
            except Exception:
                # Avoid putting provider errors, messages, or credentials in the UI error.
                state.error = ScopeCheckError('SCOPE_CLASSIFIER_FAILED')
                return False
            return not _respond_early(state.decision)

        self._rails.register_action(nova_scope_check, name='nova_scope_check')

    async def classify(self, request: ScopeRequest, classifier_callback: Classifier) -> ScopeDecision:
        # Validate without rewriting the text or interpreting its intent.
        request = ScopeRequest.model_validate(
            request.model_dump() if isinstance(request, ScopeRequest) else request, strict=True)
        async with self._lock:
            state = _CallState(request=request, callback=classifier_callback)
            token = self._call_state.set(state)
            try:
                messages = [h.model_dump() for h in request.history]
                messages.append({'role':'user', 'content':request.message})
                try:
                    async with asyncio.timeout(self.timeout):
                        # Explicit fresh public state avoids the implicit history cache.
                        # Despite the API name, rails=['input'] disables dialog/generation.
                        result = await self._rails.generate_async(messages=messages,
                            options={'rails':['input'], 'log':{'activated_rails':True}},
                            state={'events':[]})
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    raise ScopeCheckError('SCOPE_TIMEOUT') from None
                except Exception:
                    # The action may have completed and the rail runtime itself failed.
                    if state.error is not None:
                        raise state.error from None
                    raise ScopeCheckError('SCOPE_ENGINE_FAILED') from None
                if state.error is not None:
                    raise state.error
                if state.calls == 0:
                    raise ScopeCheckError('SCOPE_ACTION_NOT_EXECUTED')
                if state.calls != 1:
                    raise ScopeCheckError('SCOPE_ACTION_REPEATED')
                if state.decision is None:
                    raise ScopeCheckError('SCOPE_DECISION_MISSING')
                if not isinstance(result, self._generation_response) or result.log is None:
                    raise ScopeCheckError('SCOPE_RAIL_CONTRACT_MISMATCH')
                active = result.log.activated_rails
                if any(rail.type in {'dialog','output','retrieval'} for rail in active):
                    raise ScopeCheckError('SCOPE_UNEXPECTED_RAIL')
                scope_rails = [rail for rail in active
                               if rail.type == 'input' and rail.name == 'nova scope check']
                if not scope_rails or any(rail.stop for rail in scope_rails) != _respond_early(state.decision):
                    raise ScopeCheckError('SCOPE_RAIL_CONTRACT_MISMATCH')
                content = (result.response[-1].get('content','')
                           if isinstance(result.response,list) and result.response else result.response)
                if not _respond_early(state.decision) and content != request.message:
                    raise ScopeCheckError('SCOPE_INPUT_CHANGED')
                # Ignore NeMo's generic refusal text; caller renders by structured reason.
                return state.decision
            finally:
                self._call_state.reset(token)
                # The public explanation object otherwise retains the most
                # recent Colang conversation on this shared instance. No
                # prompts or user conversation should survive a scope check.
                explanation = self._rails.explain()
                explanation.colang_history = None
                explanation.llm_calls.clear()


async def classify(request: ScopeRequest, classifier_callback: Classifier) -> ScopeDecision:
    """Convenience entry; reuse NemoScopeAdapter for normal multi-request use."""
    return await NemoScopeAdapter().classify(request, classifier_callback)
