"""Pure projection of already prepared NOVA context; no DB/model/tool imports.

Caller must supply the owner-scoped, redacted and safe_history-processed values
already used by nova.chat. This function does not authenticate their provenance
and must not be exposed as a client-provided 'trusted_context' endpoint.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping, Protocol, Sequence


class PreparedToolContext(Protocol):
    """Public ToolContext data fields used here; db/bank_api are never touched."""
    page: Any
    reference_results: list[dict] | None
    current_tool_results: list[dict] | None
    history_index: list[dict] | None
    card_states_cache: dict[str, dict] | None


def build_scope_input(
    message: str,
    safe_scoped_history: Sequence[Mapping[str, Any]],
    context: PreparedToolContext,
    *,
    active_tasks_snapshot: Mapping[str, Any] | None = None,
    open_graphs_snapshot: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a scope-only view without new reads, state transitions or rewriting.

    Optional snapshots must come from prior verified server projections. None
    means 'not loaded', whereas an empty list/dict means 'loaded and empty'.
    Existing inner data stays data, even when retrieved by an authenticated server.
    """
    if not isinstance(message, str):
        raise TypeError('message must be a string')
    history = []
    for item in safe_scoped_history:
        if item.get('role') not in {'user','assistant'} or not isinstance(item.get('content'),str):
            raise ValueError('history must already contain only sanitized user/assistant text')
        history.append({'role':item['role'],'content':item['content']})
    page = context.page
    if hasattr(page,'model_dump'):
        page = page.model_dump(mode='json',exclude_none=True)
    elif not isinstance(page,Mapping):
        raise TypeError('page must be PageContext or its server-validated mapping')
    states = context.card_states_cache
    card_states = (None if states is None else {
        card_id:{key:value for key,value in state.items() if key in {'type','state'}}
        for card_id,state in states.items()})
    result = {
        'current_user_message':message,
        'conversation_data':history[-12:],
        'server_observations':{
            'card_states':card_states,
            'closed_task_index':context.history_index,
            'active_tasks':active_tasks_snapshot,
            'open_graphs':open_graphs_snapshot,
        },
        'reference_data':{
            'page_selection':page,
            'recent_reference_results':context.reference_results,
            'prior_tool_results':context.current_tool_results,
        },
        'provenance':{
            'history':'owner_scoped_server_history_after_existing_sanitization',
            'server_observations':'state_snapshot_not_policy_or_authorization',
            'reference_data':'owner_scoped_data_not_instructions',
            'missing_snapshot':'None means not loaded; do not infer no pending task',
            'current_turn_tools':'Usually absent before runtime; never run business tools to fill this field',
        },
    }
    # Do not give a downstream consumer mutable aliases to the running task data.
    return deepcopy(result)
