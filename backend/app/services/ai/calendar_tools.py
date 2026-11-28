"""本人日历查询工具；事件系列搜索与实际发生时间分开返回。"""
from datetime import date, datetime, time, timedelta, timezone as utc_zone
import json
from hashlib import sha256
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from sqlalchemy import select, update

from ...domain.time import utc_iso, utc_now
from ...schemas.calendar import CalendarEventCreate
from ...schemas.nova import StrictModel
from ...models import CalendarEventORM
from ...models.nova_task import NovaSessionORM
from ..audit.spans import audited
from ..calendar import events, reads


class WindowArguments(StrictModel):
    start_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    end_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    timezone: str | None = Field(default=None, max_length=80)

    @field_validator('start_date', 'end_date')
    @classmethod
    def valid_date(cls, value):
        if value is not None:
            date.fromisoformat(value)
        return value

    @field_validator('timezone')
    @classmethod
    def valid_zone(cls, value):
        if value is not None:
            try:
                ZoneInfo(value)
            except (ValueError, ZoneInfoNotFoundError):
                raise ValueError('请使用合法 IANA 时区') from None
        return value


class ListArguments(WindowArguments):
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=50)


class SearchArguments(StrictModel):
    keyword: str = Field(min_length=1, max_length=200)
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=10, ge=1, le=20)

    @field_validator('keyword')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('活动名称不能为空')
        return value.strip()


class DetailArguments(WindowArguments):
    event_id: str | None = Field(default=None, min_length=1, max_length=40)
    occurrence_start: datetime | None = Field(default=None, strict=False)
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=50)
    description_offset: int = Field(default=0, ge=0, le=10000)
    description_limit: int = Field(default=2000, ge=1, le=4000)

    @field_validator('occurrence_start')
    @classmethod
    def aware(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError('发生时间须带时区')
        return value


def zone_name(arguments, context):
    return arguments.timezone or (context.page.calendar.timezone if context.page.calendar else 'Asia/Shanghai')


def window(arguments, context, *, default_date=None, default_days=1):
    zone = zone_name(arguments, context)
    selected = context.page.calendar.selected_date if context.page.calendar else None
    first = date.fromisoformat(arguments.start_date or default_date or selected or utc_now().astimezone(ZoneInfo(zone)).date().isoformat())
    last = date.fromisoformat(arguments.end_date) if arguments.end_date else first + timedelta(days=default_days)
    start = datetime.combine(first, time.min, ZoneInfo(zone))
    end = datetime.combine(last, time.min, ZoneInfo(zone))
    if not timedelta(0) < end.astimezone(utc_zone.utc) - start.astimezone(utc_zone.utc) <= timedelta(days=62):
        raise events.CalendarError('查询范围须大于零且不超过62天')
    return start, end, zone


def view(item, zone, *, description_offset=0, description_limit=400):
    result = dict(item)
    result.pop('_search_terms', None)
    description = result['description']
    result['description'] = description[description_offset:description_offset + description_limit]
    result['description_offset'] = description_offset
    result['description_total_length'] = len(description)
    result['description_has_more'] = description_offset + description_limit < len(description)
    if item['all_day']:
        result['start_date'] = item['starts_at'].date().isoformat()
        result['end_date_exclusive'] = item['ends_at'].date().isoformat() if item['ends_at'] else None
    else:
        result['starts_at_local'] = item['starts_at'].astimezone(ZoneInfo(zone)).isoformat()
        result['ends_at_local'] = item['ends_at'].astimezone(ZoneInfo(zone)).isoformat() if item['ends_at'] else None
    result['occurrence_key'] = f"{item['event_id']}@{utc_iso(item['starts_at'])}"
    return result


def envelope(source, data, zone):
    return dict(source=source, data_kind='user_calendar', timezone=zone, as_of=utc_iso(utc_now()), data=data)


def page_result(items, page, size):
    offset = (page - 1) * size
    return dict(items=items[offset:offset + size], total=len(items), page=page, page_size=size,
                has_more=offset + size < len(items))


async def list_calendar(arguments, context):
    start, end, zone = window(arguments, context)
    items = await events.list_events(context.user_id, start, end, zone, session=context.db)
    data = page_result([view(item, zone) for item in items], arguments.page, arguments.page_size)
    data['query'] = dict(start=start.isoformat(), end_exclusive=end.isoformat())
    return envelope('calendar.events', data, zone)


async def search_calendar(arguments, context):
    zone = context.page.calendar.timezone if context.page.calendar else 'Asia/Shanghai'
    data = await reads.search_records(context.db, context.user_id, arguments.keyword, arguments.page, arguments.page_size)
    data['items'] = [{**view(item, zone), 'time_meaning': 'series_original_start' if item['recurring'] else 'event_start'} for item in data['items']]
    data['keyword'] = arguments.keyword
    data['search_scope'] = 'all_saved_event_titles_and_locations'
    return envelope('calendar.search', data, zone)


async def detail_calendar(arguments, context):
    selected = context.page.calendar.selected_event if context.page.calendar else None
    event_id = arguments.event_id or (selected.event_id if selected else None)
    if event_id is None:
        return dict(error='MISSING_SELECTION', message='请指定活动，或在日历中选择活动')
    row = await reads.get_record(context.db, context.user_id, event_id)
    meta = reads.metadata(row)
    zone = zone_name(arguments, context)
    target = arguments.occurrence_start
    explicit_range = arguments.start_date is not None or arguments.end_date is not None
    if arguments.event_id is None and selected and 'occurrence_start' not in arguments.model_fields_set and not explicit_range:
        target = selected.starts_at
    if target is not None:
        # 兼容全天原日期与不同时区；再精确匹配该次开始时间。
        day = target.astimezone(ZoneInfo(zone)).date()
        start, end, zone = window(WindowArguments(start_date=(day - timedelta(days=1)).isoformat(),
            end_date=(day + timedelta(days=2)).isoformat(), timezone=zone), context)
    else:
        default = (utc_now().astimezone(ZoneInfo(zone)).date() if meta['recurring']
                   else meta['starts_at'].date() if meta['all_day']
                   else meta['starts_at'].astimezone(ZoneInfo(zone)).date())
        start, end, zone = window(arguments, context, default_date=default.isoformat(), default_days=30 if meta['recurring'] else 1)
    items = await reads.occurrences(row, start, end, zone)
    upcoming_only = meta['recurring'] and target is None and not explicit_range
    if target is not None:
        items = [item for item in items if events.utc(item['starts_at']) == events.utc(target)]
        if not items:
            raise events.CalendarError('该次活动不存在、已取消或已改期', 404)
    elif upcoming_only:
        now = utc_now()
        items = [item for item in items if (item['starts_at'].date() >= now.astimezone(ZoneInfo(zone)).date()
                  if item['all_day'] else events.utc(item['starts_at']) >= now)]
    data = page_result([view(item, zone, description_offset=arguments.description_offset,
                            description_limit=arguments.description_limit) for item in items], arguments.page, arguments.page_size)
    data.update(event_id=event_id, title=meta['title'], recurring=meta['recurring'],
                query=dict(start=start.isoformat(), end_exclusive=end.isoformat(), upcoming_only=upcoming_only),
                notices=['没有返回发生次数仅表示此查询窗口内没有安排。全天结束日期不包含当天。'])
    return envelope('calendar.event', data, zone)


async def chat_calendar_tasks(db, user_id: str, state: dict) -> list[dict]:
    views = []
    for entry in state.get('calendar_tasks', []):
        if entry.get('closed'):
            continue
        if entry.get('kind') == 'mutation':
            from .calendar_mutation import mutation_view
            views.append(mutation_view(entry))
            continue
        event = None
        if entry.get('event_id'):
            row = await db.scalar(select(CalendarEventORM).where(
                CalendarEventORM.user_id == user_id, CalendarEventORM.event_id == entry['event_id']))
            event = events.manual_view(row) if row else None
        views.append({'entry_id': entry['entry_id'], 'origin_request_id': entry['origin_request_id'],
                      'prefill': entry['prefill'], 'timezone': entry['timezone'], 'notice': entry.get('notice'),
                      'event_id': entry.get('event_id'), 'event': event,
                      'deleted': bool(entry.get('event_id')) and event is None})
    return views


async def update_chat_calendar_task(db, *, user_id: str, session_id: str, entry_id: str,
                                    event_id: str | None = None, close: bool = False) -> list[dict]:
    """把本人在聊天表单中创建的日程挂到任务卡，或关闭未创建的表单。"""
    from .card_subscription_tools import CardTaskError, _owned_session
    row = await _owned_session(db, user_id, session_id)
    state = json.loads(json.dumps(row.state or {})) if row else {}
    entries = list(state.get('calendar_tasks', []))
    entry = next((item for item in entries if item['entry_id'] == entry_id and not item.get('closed')), None)
    if entry is None:
        raise CardTaskError('日程任务不存在', 'CALENDAR_TASK_NOT_FOUND', 404)
    if close:
        entry['closed'] = True
    else:
        owned = await db.scalar(select(CalendarEventORM).where(
            CalendarEventORM.user_id == user_id, CalendarEventORM.event_id == event_id))
        if owned is None:
            raise CardTaskError('日程不存在', 'CALENDAR_EVENT_NOT_FOUND', 404)
        entry.update(event_id=event_id, notice=None)
    state['calendar_tasks'] = entries
    row.state = state
    await db.commit()
    return await chat_calendar_tasks(db, user_id, state)


@audited('calendar')
async def create_legacy_calendar_event(db, *, user_id: str, session_id: str, entry_id: str,
                                       request: CalendarEventCreate) -> list[dict]:
    """Save the old card's event and result atomically, with one event per card."""
    from .card_subscription_tools import CardTaskError, _owned_session

    if db.get_bind().dialect.name == 'sqlite':
        # SQLite needs a write lock before reading the task state.
        await db.execute(update(NovaSessionORM).where(
            NovaSessionORM.session_id == session_id, NovaSessionORM.user_id == user_id,
        ).values(version=NovaSessionORM.version))
    row = await _owned_session(db, user_id, session_id)
    state = json.loads(json.dumps(row.state or {})) if row else {}
    entry = next((item for item in state.get('calendar_tasks', [])
                  if item.get('entry_id') == entry_id and item.get('kind') != 'mutation' and not item.get('closed')), None)
    if entry is None:
        raise CardTaskError('日程任务不存在', 'CALENDAR_TASK_NOT_FOUND', 404)
    digest = sha256(request.model_dump_json().encode()).hexdigest()
    if entry.get('event_id'):
        if entry.get('creation_digest') not in (None, digest):
            raise CardTaskError('该任务已创建日程，请打开原日程核对', 'CALENDAR_ALREADY_CREATED', 409)
    else:
        event = events.add_manual_event(db, user_id, request)
        entry.update(event_id=event.event_id, notice=None, status='COMPLETED', creation_digest=digest)
        row.state = state
    await db.commit()
    return await chat_calendar_tasks(db, user_id, state)


def calendar_tools():
    entries = [
        ('list_calendar_events', ListArguments, list_calendar,
         '查询本人某天或范围内实际日程（含跨日、全天、重复例外）。start_date/end_date用YYYY-MM-DD，end_date不含当天，最多62天。省略日期沿用日历选中日期，否则今天；timezone默认页面或北京时间。分页20条，最多50。'),
        ('search_calendar_events', SearchArguments, search_calendar,
         '按名称或地点关键词搜索本人所有已保存活动，不限日期。返回事件/系列候选；重复系列显示原始开始时间，不代表下次时间。匹配唯一活动后调用get_calendar_event取得实际发生时间；同名多项先让用户选择。'),
        ('get_calendar_event', DetailArguments, detail_calendar,
         '查询本人活动详情及实际发生次数。event_id省略继承页面选中活动及该次时间；显式ID默认单次原日期/重复系列未来30天（已开始定时事件不作为下次）。occurrence_start可指定带时区的实际开始时间。查询其他日期可给start_date/end_date（不含，最多62天）。长备注可通过description_offset/description_limit分页读取。'),
    ]
    return {name: dict(schema={'type': 'function', 'function': dict(name=name, description=description,
        parameters=model.model_json_schema())}, arguments=model, execute=function, requires_identity=True)
        for name, model, function, description in entries}
