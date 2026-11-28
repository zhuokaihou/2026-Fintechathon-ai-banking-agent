import { apiClient } from './api';
import type { ScheduledLock } from './bank';

export interface CalendarEvent {
  event_id: string;
  title: string;
  description: string;
  location: string;
  starts_at: string;
  ends_at: string | null;
  all_day: boolean;
  recurring: boolean;
  source: 'manual' | 'ics';
}

export interface EventCreate {
  title: string;
  description: string;
  location: string;
  starts_at: string;
  ends_at: string | null;
}

export const listEvents = (start: string, end: string, timeZone: string) =>
  apiClient.get<CalendarEvent[]>('/calendar/events', { params: { start, end, time_zone: timeZone } }).then(r => r.data);
export const createEvent = (event: EventCreate, requestId: string) =>
  apiClient.post<CalendarEvent>('/calendar/events', event, {
    headers: {'Idempotency-Key': requestId},
  }).then(r => r.data);
export const updateEvent = (id: string, event: EventCreate) =>
  apiClient.put<CalendarEvent>(`/calendar/events/${encodeURIComponent(id)}`, event).then(r => r.data);
export const deleteEvent = (id: string) => apiClient.delete(`/calendar/events/${id}`);
export const importCalendar = (file: File, timeZone: string) => {
  const body = new FormData();
  body.append('file', file);
  body.append('time_zone', timeZone);
  return apiClient.post<{ created: number; updated: number; skipped: number; total: number }>(
    '/calendar/import', body, { headers: { 'Content-Type': 'multipart/form-data' } },
  ).then(r => r.data);
};

/** 日历中的资金与任务事件。money: actual=已发生资金流，expected=确定会发生的预计资金流，null=不计入。 */
export interface CalendarActivity {
  item_id: string;
  kind: 'transaction' | 'subscription' | 'scheduled_transfer' | 'custom_task';
  type: string;
  at: string;
  title: string;
  detail: string | null;
  status: string;
  amount_fen: number | null;
  money: 'actual' | 'expected' | null;
  /** 定时任务/定时转账编号，以及本页可执行的操作。 */
  task_id: string | null;
  actions: ('start' | 'resume' | 'finish' | 'cancel' | 'edit')[];
  lock: ScheduledLock | null;
}

export const listActivity = (start: string, end: string) =>
  apiClient.get<CalendarActivity[]>('/calendar/activity', { params: { start, end } }).then(r => r.data);
