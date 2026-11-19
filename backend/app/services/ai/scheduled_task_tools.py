"""NOVA 自定义定时任务的查询与会话视图；任务卡的读写在 task_cards.scheduled。

开始执行、完成和取消由本人在任务卡中点击；NOVA 不代为开始或结束任务。
"""

from ...domain.time import utc_iso, utc_now
from ...schemas.nova import StrictModel
from .. import scheduled_tasks as tasks

FIELD_LABELS = {'description': '任务内容', 'run_date': '执行日期', 'run_time': '执行时间'}
MAX_CHAT_SCHEDULED_TASKS = 30
YUAN_PATTERN = r'^\d{1,9}(\.\d{1,2})?$'


class ScheduledListArguments(StrictModel):
    include_completed: bool = False


def envelope(source, data):
    return dict(source=source, data_kind='user_schedule', as_of=utc_iso(utc_now()), data=data)


def _summary(view: dict) -> dict:
    lock = view.get('lock')
    return {key: view[key] for key in ('task_id', 'task_type', 'description', 'status', 'completed')} | {
        'scheduled_at': utc_iso(view['scheduled_at']),
        'lock_amount_fen': lock['amount_fen'] if lock else None,
        'lock_remaining_fen': lock['remaining_fen'] if lock else None}


async def list_scheduled_tasks(arguments, context):
    items = (await tasks.list_all(context.db, context.user_id))['items']
    if not arguments.include_completed:
        items = [item for item in items if not item['completed']]
    return envelope('scheduled_tasks.list', dict(items=[_summary(item) for item in items], total=len(items)))


async def chat_scheduled_tasks(db, user_id: str, state: dict) -> list[dict]:
    from .task_cards.scheduled import card_view, lock_accounts
    views = []
    accounts = None
    for entry in state.get('scheduled_tasks', []):
        if entry.get('closed'):
            continue
        task = await tasks.owned_view(db, user_id, entry['task_id']) if entry.get('task_id') else None
        if entry.get('task_id') and task is None:
            continue
        if accounts is None:
            accounts = await lock_accounts(db, user_id)
        views.append({'entry_id': entry['entry_id'], 'origin_request_id': entry['origin_request_id'],
                      'prefill': entry['prefill'], 'notice': entry.get('notice'), 'task': task,
                      'card': card_view(entry, task, accounts)})
    return views


def scheduled_task_tools():
    entries = [
        ('list_scheduled_tasks', ScheduledListArguments, list_scheduled_tasks,
         '只读查询本人定时任务（自定义任务和定时转账）：内容、执行时间、状态及锁定资金。默认只列未完成的。'),
    ]
    return {name: dict(schema={'type': 'function', 'function': dict(name=name, description=description,
        parameters=model.model_json_schema())}, arguments=model, execute=function, requires_identity=True)
        for name, model, function, description in entries}
