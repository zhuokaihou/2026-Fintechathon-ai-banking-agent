"""User-confirmed calendar mutations prepared by NOVA."""
import json
from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select

from ...domain.time import utc_iso
from ...models import CalendarEventORM
from ..calendar import events, reads
from .card_subscription_tools import CardTaskError, _owned_session


CHANGE_FIELDS = ('title', 'start_date', 'start_time', 'end_date', 'end_time', 'location', 'description')
FILTER_FIELDS = ('match_title', 'match_date', 'match_time', 'match_date_from', 'match_date_to',
                 'match_time_from', 'match_time_to', 'event_ids')


def _snapshot(row: CalendarEventORM) -> dict:
    return {'updated_at': utc_iso(events.utc(row.updated_at)), 'starts_at': utc_iso(events.utc(row.starts_at)),
            'ends_at': utc_iso(events.utc(row.ends_at)) if row.ends_at else None,
            'title': row.title, 'location': row.location, 'description': row.description}


def _target(row: CalendarEventORM, zone: str) -> dict:
    z = ZoneInfo(zone)
    return {'event_id': row.event_id, 'title': row.title,
            'starts_at_local': events.utc(row.starts_at).astimezone(z).isoformat(),
            'ends_at_local': events.utc(row.ends_at).astimezone(z).isoformat() if row.ends_at else None,
            'location': row.location, 'recurring': bool(row.ics_text)}


async def _matches(db, user_id: str, filters: dict, zone: str) -> list[CalendarEventORM]:
    rows = (await db.scalars(select(CalendarEventORM).where(CalendarEventORM.user_id == user_id)
                             .order_by(CalendarEventORM.starts_at, CalendarEventORM.event_id))).all()
    if filters.get('event_ids'):
        requested = set(filters['event_ids'])
        rows = [row for row in rows if row.event_id in requested]
        if len(rows) != len(requested):
            raise CardTaskError('部分日程不存在或无权访问', 'CALENDAR_EVENT_NOT_FOUND', 404)
    if filters.get('match_title'):
        needle = filters['match_title'].casefold()
        rows = [row for row in rows if any(needle in term.casefold() for term in reads.metadata(row)['_search_terms'])]
    if any(filters.get(key) for key in ('match_date', 'match_time', 'match_date_from', 'match_date_to',
                                       'match_time_from', 'match_time_to')):
        z = ZoneInfo(zone)
        wanted_day = date.fromisoformat(filters['match_date']) if filters.get('match_date') else None
        wanted_time = time.fromisoformat(filters['match_time']) if filters.get('match_time') else None
        day_from = date.fromisoformat(filters['match_date_from']) if filters.get('match_date_from') else None
        day_to = date.fromisoformat(filters['match_date_to']) if filters.get('match_date_to') else None
        time_from = time.fromisoformat(filters['match_time_from']) if filters.get('match_time_from') else None
        time_to = time.fromisoformat(filters['match_time_to']) if filters.get('match_time_to') else None
        if day_from and day_to and day_to < day_from:
            raise CardTaskError('结束日期不得早于开始日期', 'CALENDAR_INVALID_FILTER')
        if time_from and time_to and time_to < time_from:
            raise CardTaskError('结束时间不得早于开始时间', 'CALENDAR_INVALID_FILTER')
        def matching(local):
            local_day = local.date()
            local_time = local.time().replace(second=0, microsecond=0, tzinfo=None)
            return ((wanted_day is None or local_day == wanted_day) and
                    (day_from is None or local_day >= day_from) and (day_to is None or local_day <= day_to) and
                    (wanted_time is None or local_time == wanted_time) and
                    (time_from is None or local_time >= time_from) and (time_to is None or local_time <= time_to))
        selected = []
        for row in rows:
            if row.ics_text and (wanted_day or day_from or day_to):
                first_day = wanted_day or day_from or (day_to - timedelta(days=61))
                last_day = wanted_day or day_to or (day_from + timedelta(days=61))
                if (last_day - first_day).days > 61:
                    raise CardTaskError('重复日程查询范围最多 62 天', 'CALENDAR_FILTER_TOO_WIDE')
                start = datetime.combine(first_day, time.min, z)
                occurrences = await reads.occurrences(row, start, datetime.combine(last_day + timedelta(days=1), time.min, z), zone)
                if any(matching(item['starts_at'].astimezone(z)) for item in occurrences):
                    selected.append(row)
            elif matching(events.utc(row.starts_at).astimezone(z)):
                selected.append(row)
        rows = selected
    if len(rows) > 50:
        raise CardTaskError('匹配超过 50 项，请缩小筛选范围', 'CALENDAR_TOO_MANY_MATCHES')
    return rows


def mutation_view(entry: dict) -> dict:
    from .task_cards.calendar import card_view
    return {**{key: entry.get(key) for key in ('kind', 'entry_id', 'origin_request_id', 'action', 'timezone',
            'filters', 'changes', 'targets', 'status', 'result')}, 'card': card_view(entry)}


def _local_start(changes: dict, zone: str, original: datetime | None = None) -> datetime | None:
    if original is None and not (changes.get('start_date') and changes.get('start_time')):
        return None
    local = original.astimezone(ZoneInfo(zone)) if original else None
    day = date.fromisoformat(changes['start_date']) if changes.get('start_date') else local.date()
    clock = time.fromisoformat(changes['start_time']) if changes.get('start_time') else local.timetz().replace(tzinfo=None)
    return datetime.combine(day, clock, ZoneInfo(zone)).astimezone(timezone.utc)


def _times(changes: dict, zone: str, row: CalendarEventORM | None) -> tuple[datetime, datetime | None]:
    old_start = events.utc(row.starts_at) if row else None
    old_end = events.utc(row.ends_at) if row and row.ends_at else None
    start = _local_start(changes, zone, old_start)
    if start is None:
        raise CardTaskError('请填写事件名称、日期和开始时间', 'CALENDAR_MISSING_FIELDS')
    if changes.get('end_time'):
        day = date.fromisoformat(changes.get('end_date') or start.astimezone(ZoneInfo(zone)).date().isoformat())
        end = datetime.combine(day, time.fromisoformat(changes['end_time']), ZoneInfo(zone)).astimezone(timezone.utc)
    elif row and old_end:
        end = start + (old_end - old_start)
    else:
        end = None
    if end is not None and end <= start:
        raise CardTaskError('结束时间必须晚于开始时间', 'CALENDAR_INVALID_TIME')
    return start, end


async def confirm_calendar_task(db, *, user_id: str, session_id: str, entry_id: str,
                                card_version: int | None = None) -> list[dict]:
    """本人确认执行。只按卡上已保存的字段写入日历；卡片在本人核对后被改过则拒绝。"""
    from .calendar_tools import chat_calendar_tasks
    session = await _owned_session(db, user_id, session_id)
    state = json.loads(json.dumps(session.state or {})) if session else {}
    entry = next((item for item in state.get('calendar_tasks', []) if item.get('entry_id') == entry_id and item.get('kind') == 'mutation'), None)
    if entry is None or entry.get('closed') or entry.get('status') != 'PENDING':
        raise CardTaskError('日程任务不存在或已完成', 'CALENDAR_TASK_NOT_FOUND', 404)
    if card_version is not None and card_version != entry.get('card_version', 0):
        raise CardTaskError('日程卡已被更新，请核对最新内容后再确认', 'STALE_CARD_VERSION', 409)
    values = dict(entry.get('changes') or {})
    action, zone = entry['action'], entry['timezone']
    if 'title' in values and not values['title'].strip():
        raise CardTaskError('事件名称不能为空', 'CALENDAR_MISSING_TITLE')
    if values.get('end_date') and not values.get('end_time'):
        raise CardTaskError('填写结束日期时还需填写结束时间', 'CALENDAR_INVALID_TIME')
    result = []
    if action == 'add':
        if not values.get('title') or not values.get('title').strip():
            raise CardTaskError('请填写事件名称', 'CALENDAR_MISSING_TITLE')
        start, end = _times(values, zone, None)
        row = CalendarEventORM(event_id=f'CE{uuid4().hex}', user_id=user_id, title=values['title'].strip(),
                               starts_at=start, ends_at=end, location=values.get('location', ''),
                               description=values.get('description', ''), time_zone=zone)
        db.add(row)
        result.append(_target(row, zone))
    else:
        ids = [target['event_id'] for target in entry['targets']]
        rows = (await db.scalars(select(CalendarEventORM).where(CalendarEventORM.user_id == user_id,
                    CalendarEventORM.event_id.in_(ids)).with_for_update())).all()
        by_id = {row.event_id: row for row in rows}
        if len(by_id) != len(ids) or any(_snapshot(by_id[event_id]) != snapshot for event_id, snapshot in entry['snapshots'].items()):
            raise CardTaskError('日程已变化，请重新筛选后操作', 'CALENDAR_STALE_TASK', 409)
        for event_id in ids:
            row = by_id[event_id]
            if action == 'delete':
                result.append(_target(row, zone))
                await db.delete(row)
            else:
                if row.ics_text:
                    raise CardTaskError('导入日程暂不能修改', 'IMPORTED_EVENT_NOT_EDITABLE')
                start, end = _times(values, zone, row)
                row.starts_at, row.ends_at = start, end
                for key in ('title', 'location', 'description'):
                    if key in values:
                        setattr(row, key, values[key])
                result.append(_target(row, zone))
    entry['status'] = 'COMPLETED'
    entry['result'] = result
    entry['changes'] = values
    entry['card_version'] = entry.get('card_version', 0) + 1
    session.state = state
    await db.commit()
    return await chat_calendar_tasks(db, user_id, state)
