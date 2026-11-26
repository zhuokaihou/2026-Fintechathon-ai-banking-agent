"""NOVA tool scope and the data projection used during tool planning."""
import re
from dataclasses import dataclass

from ...security.agent_guard import security_event

# Tool names can have several actions. Treat unclassified tools as writes.
ACTION_FIELDS = {
    'manage_task_card': ('action', 'card_type'),
    'manage_transfer_task': ('action',),
    'manage_collection_request': ('action',),
    'manage_payment_requests': ('action',),
    'manage_subscription_task': ('action',),
    'preview_card_operation': ('task_action', 'action'),
    'manipulate_calender_event': ('action',),
    'manage_scheduled_task': ('action',),
    'assess_wealth_risk': ('action',),
    'plan_wealth': ('kind',),
    'manage_wealth_positions': ('kind',),
    'show_wealth_returns': ('kind',),
}

READ_VARIANTS = {
    'manage_task_card': {'read'},
    'manage_payment_requests': {'list'},
    'plan_wealth': {'detail', 'compare'},
    'manage_wealth_positions': {'positions'},
    'show_wealth_returns': {'returns'},
}

# Only these fields can be resolved after a prerequisite read. A previously
# provided field always stays fixed.
REFERENCES = {
    'preview_card_operation': ('card_id', 'list_cards'),
    'get_card': ('card_id', 'list_cards'),
    'get_calendar_event': ('event_id', 'list_calendar_events', 'search_calendar_events'),
    'get_transaction': ('tx_id', 'list_transactions'),
    'get_shop_product': ('product_id', 'list_shop_products'),
    'prepare_shop_purchase': ('product_id', 'list_shop_products'),
    'get_subscription': ('subscription_id', 'list_subscriptions'),
    'get_shop_order': ('order_id', 'list_shop_orders'),
    'manage_scheduled_task': ('task_id', 'list_scheduled_tasks'),
}

# These values are placed in data messages only. Textual descriptions, names,
# notes, source URLs and amounts are never copied into the planning loop.
_OBJECT_KEYS = {
    'account_id', 'card_id', 'subscription_id', 'event_id', 'tx_id', 'product_id',
    'order_id', 'task_id', 'candidate_id', 'card_ordinal', 'lost_card_ordinal', 'option_id',
    'contact_id', 'candidate_index', 'subscription_task_id', 'request_id',
}
_OBJECT_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}')
_SCALAR_KEYS = {'total', 'page', 'page_size', 'has_more', 'task_opened',
                'task_updated', 'form_opened', 'created', 'ambiguous'}


def planning_projection(value: dict) -> dict:
    if value.get('error'):
        code = value['error']
        return {'failed': True, 'error': code if isinstance(code, str) and
                re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', code) else 'TOOL_EXECUTION_FAILED'}
    if 'local_time' in value and 'timezone' in value:
        # This tool returns a server timestamp and a validated IANA timezone.
        from datetime import datetime
        try:
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(value['timezone'])
            at = datetime.fromisoformat(value['local_time'])
        except (ValueError, TypeError, KeyError):
            return {}
        return {'timezone': zone.key, 'local_time': at.isoformat()}
    if isinstance(value.get('card'), dict):
        card = value['card']
        safe = {key: item for key, item in card.items() if key in _OBJECT_KEYS
                and (type(item) is int or isinstance(item, str) and _OBJECT_ID.fullmatch(item))}
        if card.get('card_type') in {
                'transfer', 'collection', 'contact', 'calendar', 'shop', 'scheduled', 'subscription',
                'payment_request', 'card_virtual', 'card_select', 'card_operation', 'bill',
                'wealth_purchase', 'wealth_planning', 'wealth_redemption', 'wealth_risk', 'wealth_returns', 'wealth_view'}:
            safe['card_type'] = card['card_type']
        if card.get('status') in {'DRAFT', 'COMPLETED', 'CANCELLED', 'SUCCEEDED', 'WAITING_USER', 'READY'}:
            safe['status'] = card['status']
        options = card.get('options') or {}
        if options:
            safe['options'] = {key: planning_projection({'data': {'items': rows}}).get('items', [])
                               for key, rows in options.items() if isinstance(rows, list)}
        return {'card': safe}
    if isinstance(value.get('cards'), list):
        return {'cards': [planning_projection({'card': card}).get('card', {})
                          for card in value['cards'][:10] if isinstance(card, dict)]}
    data = value.get('data')
    if not isinstance(data, dict):
        return {}
    result = {key: value for key, value in data.items()
              if key in _SCALAR_KEYS and type(value) in (int, bool)}
    for field in ('items', 'accounts'):
        rows = data.get(field)
        if not isinstance(rows, list):
            continue
        projected = []
        for row in rows[:10]:
            if not isinstance(row, dict):
                continue
            objects = {key: item for key, item in row.items()
                       if key in _OBJECT_KEYS and (type(item) is int or
                           isinstance(item, str) and _OBJECT_ID.fullmatch(item))}
            card = row.get('card_number')
            if isinstance(card, str) and re.fullmatch(r'[ *•]+[0-9]{4}', card):
                objects['card_last4'] = card[-4:]
            projected.append(objects)
        result[field] = projected
    return result


def variant(name: str, arguments: dict) -> tuple:
    fields = ACTION_FIELDS.get(name, ())
    if name == 'preview_card_operation' and arguments.get('task_action') == 'cancel':
        fields = ('task_action',)
    return tuple(arguments.get(field) for field in fields)


def is_read(name: str, arguments: dict, read_names: frozenset[str]) -> bool:
    if name in READ_VARIANTS:
        return (arguments.get('action') if name == 'manage_task_card' else
                variant(name, arguments)[0]) in READ_VARIANTS[name]
    return name in read_names and name not in ACTION_FIELDS


@dataclass(frozen=True)
class ToolScope:
    tools: frozenset[str]
    read_names: frozenset[str]
    read_only: bool = False
    plans: dict[str, list] | None = None
    card_types: frozenset[str] | None = None
    parent: 'ToolScope | None' = None

    def permits(self, name: str, arguments: dict) -> bool:
        return (name in self.tools
                and (not self.read_only or is_read(name, arguments, self.read_names))
                and (name != 'manage_task_card' or self.card_types is None
                     or arguments.get('card_type') in self.card_types)
                and (self.plans is None or name in self.plans))


def trusted_reference(name: str, field: str, value: object, trace: list[dict]) -> bool:
    spec = REFERENCES.get(name)
    if not spec or spec[0] != field or not isinstance(value, str):
        return False
    for item in reversed(trace):
        if item.get('name') not in spec[1:]:
            continue
        result = item.get('result') or {}
        if result.get('error'):
            return False
        return any(row.get(field) == value for row in planning_projection(result).get('items', []))
    return False


def deny_tool() -> dict:
    security_event('TOOL_SCOPE_MISMATCH')
    return {'error': 'TOOL_SCOPE_MISMATCH'}


def permits_call(scope: ToolScope, name: str, arguments, trace: list[dict]) -> bool:
    """An inner graph/node can narrow an inherited queue scope, never widen it."""
    while scope is not None:
        if not scope.permits(name, arguments.model_dump(mode='json')):
            return False
        if scope.plans is not None and not matches_plan(name, arguments, scope.plans.get(name, []), trace):
            return False
        scope = scope.parent
    return True


def matches_plan(name: str, arguments, approved: list, trace: list[dict]) -> bool:
    fields = arguments.model_dump(mode='json', exclude_unset=True)
    full = arguments.model_dump(mode='json')
    for plan in approved:
        if isinstance(plan, dict):
            if _matches_fields(fields, plan, trace):
                return True
            continue
        if variant(name, full) != variant(name, plan.model_dump(mode='json')):
            continue
        planned = plan.model_dump(mode='json', exclude_unset=True)
        # Explicit null can clear a page filter. Preserve the distinction
        # between that and an omitted field when comparing requests.
        if all(field in fields and fields[field] == value for field, value in planned.items()) and all(
            field in planned or trusted_reference(name, field, value, trace)
            for field, value in fields.items()
        ):
            return True
    return False


def _known_id(field: str, value: object, trace: list[dict]) -> bool:
    if field not in _OBJECT_KEYS or not isinstance(value, (str, int)) or isinstance(value, bool):
        return False
    def contains(data):
        if isinstance(data, dict):
            return any(key == field and item == value or contains(item) for key, item in data.items())
        return isinstance(data, list) and any(contains(item) for item in data)
    return any(contains(planning_projection(item.get('result') or {})) for item in trace)


def _matches_fields(actual: dict, planned: dict, trace: list[dict]) -> bool:
    """Freeze recursively; only an omitted object ID may come from a fresh result."""
    if not planned.keys() <= actual.keys():
        return False
    for key, value in actual.items():
        if key not in planned:
            if not _known_id(key, value, trace):
                return False
        elif isinstance(value, dict) and isinstance(planned[key], dict):
            if not _matches_fields(value, planned[key], trace):
                return False
        elif value != planned[key]:
            return False
    return True
