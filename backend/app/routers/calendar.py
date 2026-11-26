"""登录用户自己的日历事件与 .ics 上传。"""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Response, UploadFile

from ..middleware.auth import get_current_user
from ..schemas.calendar import CalendarActivityView, CalendarEventCreate, CalendarEventView, CalendarImportResult
from ..services.calendar import activity, events

router = APIRouter(prefix="/api/v1/calendar", tags=["calendar"])


def failure(error: events.CalendarError):
    return HTTPException(status_code=error.status_code, detail={"message": error.message})


@router.get("/events", response_model=list[CalendarEventView])
async def list_events(
    start: datetime, end: datetime, time_zone: str = Query(default="UTC", max_length=100),
    user: dict = Depends(get_current_user),
):
    try:
        return await events.list_events(user["user_id"], start, end, time_zone)
    except events.CalendarError as error:
        raise failure(error) from error


@router.get("/activity", response_model=list[CalendarActivityView])
async def list_activity(start: datetime, end: datetime, user: dict = Depends(get_current_user)):
    """流水、订阅扣款、定时转账与定时任务，按发生时间排列。"""
    try:
        return await activity.list_activity(user["user_id"], start, end)
    except events.CalendarError as error:
        raise failure(error) from error


@router.post("/events", response_model=CalendarEventView, status_code=201)
async def create_event(request: CalendarEventCreate, user: dict = Depends(get_current_user),
                       request_id: UUID | None = Header(default=None, alias="Idempotency-Key")):
    try:
        return await events.create_event(user["user_id"], request, request_id)
    except events.CalendarError as error:
        raise failure(error) from error


@router.put("/events/{event_id}", response_model=CalendarEventView)
async def update_event(event_id: str, request: CalendarEventCreate, user: dict = Depends(get_current_user)):
    try:
        return await events.update_event(user["user_id"], event_id, request)
    except events.CalendarError as error:
        raise failure(error) from error


@router.delete("/events/{event_id}", status_code=204)
async def delete_event(event_id: str, user: dict = Depends(get_current_user)):
    try:
        await events.delete_event(user["user_id"], event_id)
        return Response(status_code=204)
    except events.CalendarError as error:
        raise failure(error) from error


@router.post("/import", response_model=CalendarImportResult)
async def import_calendar(
    file: UploadFile = File(...), time_zone: str = Form(default="UTC", max_length=100),
    user: dict = Depends(get_current_user),
):
    try:
        if not (file.filename or "").lower().endswith(".ics"):
            raise events.CalendarError("请上传 .ics 格式的日历文件")
        data = await file.read(events.MAX_FILE_SIZE + 1)
        return await events.import_events(user["user_id"], data, time_zone)
    except events.CalendarError as error:
        raise failure(error) from error
    finally:
        await file.close()
