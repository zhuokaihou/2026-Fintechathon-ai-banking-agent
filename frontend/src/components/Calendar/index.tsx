import {focusWorkspaceTarget} from '../../utils/workspaceFocus';
import { captureActiveSession } from '../../utils/sessionAuthentication';
import Modal from '../Modal';
import { useEffect, useMemo, useRef, useState } from 'react';
import * as calendar from '../../services/calendar';
import {changeNovaTaskCard,confirmNovaCalendarTask,type NovaChatCalendarTask,type NovaPageContext} from '../../services/nova';
import { beijingTime, beijingInput } from '../../utils/time';
import './styles.css';
import { useManualPrefill } from '../../services/manualPrefill';
import { transactionTypeLabel } from '../../utils/transactionLabels';
import * as bank from '../../services/bank';
import type { NovaChatScheduledTask } from '../../services/nova';
import { fenToYuanText } from '../../utils/money';
import { CustomTaskDialog, type CustomTaskDraft } from './TaskDialogs';
import { cancelTransfer, errorMessage, yuanText } from './shared';

const pad = (n: number) => String(n).padStart(2, '0');
const dateKey = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const dayDate = (key: string) => new Date(`${key}T00:00:00`);
const timeText = (value: string) => beijingTime(value).split(' ')[1].slice(0, 5);
const eventKey = (event: calendar.CalendarEvent) => `${event.event_id}-${event.starts_at}`;
const eventDate = (event: calendar.CalendarEvent) => event.all_day ? event.starts_at.slice(0, 10) : beijingTime(event.starts_at).split(' ')[0];

function onDay(event: calendar.CalendarEvent, day: Date) {
  const key = dateKey(day);
  if (event.all_day) return event.starts_at.slice(0, 10) <= key && key < (event.ends_at?.slice(0, 10) || event.starts_at.slice(0, 10));
  const next = new Date(day.getFullYear(), day.getMonth(), day.getDate() + 1);
  const beginInstant = new Date(`${key}T00:00:00+08:00`);
  const endInstant = new Date(`${dateKey(next)}T00:00:00+08:00`);
  return new Date(event.starts_at) < endInstant && (event.ends_at ? new Date(event.ends_at) > beginInstant : eventDate(event) === key);
}

function describeTime(event: calendar.CalendarEvent) {
  if (event.all_day) return '全天';
  const start = timeText(event.starts_at);
  if (!event.ends_at) return `${start} · 时间点`;
  const end = new Date(event.ends_at);
  const endDay = beijingTime(end).split(' ')[0];
  return `${start} – ${eventDate(event) === endDay ? '' : `${endDay} `}${timeText(event.ends_at)}`;
}

const activityDate = (item: calendar.CalendarActivity) => beijingTime(item.at).split(' ')[0];
const TASK_KINDS = new Set(['custom_task', 'scheduled_transfer']);
const STATUS_LABELS: Record<string, string> = {
  SCHEDULED: '等待时间', READY: '可以开始', STARTED: '已启动 Agent', RUNNING: '进行中', FINISHED: '已完成',
  WAITING_CONFIRMATION: '待确认转账', WAITING_VERIFICATION: '待验证转账', WAITING_EXECUTION: '等待自动转账',
  EXECUTING: '转账中', RECONCILING: '核对转账结果', SUCCEEDED: '转账成功', FAILED: '转账失败', EXPIRED: '已过期，未执行',
};
const kindLabel = (item: calendar.CalendarActivity) =>
  item.kind === 'custom_task' ? '定时任务' : item.kind === 'scheduled_transfer' ? '定时转账'
    : item.kind === 'subscription' ? '订阅扣款（预计）' : transactionTypeLabel(item.type);
const yuan = (fen: number) => (Math.abs(fen) / 100).toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: 2 });
const signed = (fen: number) => `${fen > 0 ? '+' : fen < 0 ? '-' : '±'}¥${yuan(fen)}`;
// 方格较窄，万元以上用“万”缩写；完整金额放在提示里。
const compact = (fen: number) => {
  const sign = fen > 0 ? '+' : fen < 0 ? '-' : '±';
  const value = Math.abs(fen) / 100;
  return `${sign}${value >= 10000 ? `${(value / 10000).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}万` : yuan(fen)}`;
};
const flowTone = (fen: number) => fen > 0 ? 'in' : fen < 0 ? 'out' : 'flat';

interface DaySummary { events: number; tasks: number; actual: number | null; expected: number | null }
function summarize(events: calendar.CalendarEvent[], activity: calendar.CalendarActivity[]): DaySummary {
  const sum = (kind: 'actual' | 'expected') => {
    const counted = activity.filter(item => item.money === kind && item.amount_fen !== null);
    return counted.length ? counted.reduce((total, item) => total + (item.amount_fen ?? 0), 0) : null;
  };
  return { events: events.length, tasks: activity.filter(item => TASK_KINDS.has(item.kind)).length, actual: sum('actual'), expected: sum('expected') };
}

type AgendaEntry = { at: number; event: calendar.CalendarEvent } | { at: number; activity: calendar.CalendarActivity };

type ActivityAction = calendar.CalendarActivity['actions'][number];
const ACTION_LABELS: Record<ActivityAction, string> = {
  start: '开始执行', resume: '继续办理', finish: '完成任务', edit: '修改', cancel: '取消任务',
};
// 到点的自定义任务即可开始；后端开始时会再核对时间。
const activityActions = (item: calendar.CalendarActivity, now: number): ActivityAction[] =>
  item.kind === 'custom_task' && item.status === 'SCHEDULED' && new Date(item.at).getTime() <= now && !item.actions.includes('start')
    ? ['start', ...item.actions] : item.actions;

function lockText(lock: bank.ScheduledLock) {
  if (lock.status === 'HELD') return `已锁定活期 ${yuanText(lock.amount_fen)}${lock.used_fen ? ` · 已用 ${yuanText(lock.used_fen)} · 剩余 ${yuanText(lock.remaining_fen)}` : ''}`;
  return `锁定 ${yuanText(lock.amount_fen)} · 已用 ${yuanText(lock.used_fen)}${lock.returned_fen ? ` · 已退回 ${yuanText(lock.returned_fen)}` : ''}`;
}

function ActivityRow({ item, now, disabled, onAction }: {
  item: calendar.CalendarActivity; now: number; disabled: boolean; onAction: (item: calendar.CalendarActivity, action: ActivityAction) => void;
}) {
  const tone = item.amount_fen === null ? '' : item.money === 'expected' ? 'expected' : item.money === 'actual' ? flowTone(item.amount_fen) : 'flat';
  const actions = activityActions(item, now);
  const label = (action: ActivityAction) => action !== 'cancel' ? ACTION_LABELS[action]
    : item.kind === 'scheduled_transfer' ? '撤销转账' : item.lock?.status === 'HELD' ? '取消任务并退回资金' : '取消任务';
  return <li className={`calendar-activity ${item.kind}`} id={`calendar-item-${item.item_id}`} tabIndex={-1}>
    <div className="calendar-event-meta"><span>{timeText(item.at)}</span><small>{kindLabel(item)}{STATUS_LABELS[item.status] ? ` · ${STATUS_LABELS[item.status]}` : ''}</small></div>
    <div className="calendar-activity-row">
      <h3>{item.title}</h3>
      {item.amount_fen !== null && <strong className={`calendar-flow ${tone}`}>{signed(item.amount_fen)}</strong>}
    </div>
    {item.detail && <p className="calendar-description">{item.detail}</p>}
    {item.lock && <small className="calendar-activity-note">{lockText(item.lock)}</small>}
    {item.kind === 'scheduled_transfer' && item.amount_fen !== null && item.money === null && <small className="calendar-activity-note">
      {item.status === 'SUCCEEDED' ? '已执行，实际金额计入当天资金流动'
        : item.status === 'EXPIRED' ? '超过预定时间仍未完成确认或验证，已过期作废，锁定资金已退回' : '尚未确认或未执行，不计入预计变动'}</small>}
    {item.kind === 'scheduled_transfer' && item.actions.includes('cancel') && <small className="calendar-activity-note">定时转账不能修改，如需调整请撤销后重新设置</small>}
    {item.kind === 'custom_task' && <small className="calendar-activity-note">任务描述中提到的金额不计入资金变动</small>}
    {actions.length > 0 && <div className="calendar-item-actions">{actions.map(action =>
      <button key={action} type="button" disabled={disabled} className={action === 'cancel' ? 'calendar-delete' : action === 'edit' ? 'secondary' : ''}
        onClick={() => onAction(item, action)}>{label(action)}</button>)}</div>}
  </li>;
}

export interface CalendarProps {
  revision: number;
  onContextChange?: (context: NovaPageContext) => void;
  accounts: bank.Account[];
  /** 锁定或退回资金后刷新银行账户。 */
  onFundsChanged?: () => void;
  /** 开始执行自定义任务后交给 NOVA 办理。 */
  onDispatch: (task: bank.ScheduledTask) => void;
  onGoTransfer: () => void;
  /** NOVA 要求定位某个定时任务。 */
  focusRequest?: { taskId: string };
  onFocused?: () => void;
}

export default function Calendar({ revision, onContextChange, accounts, onFundsChanged, onDispatch, onGoTransfer, focusRequest, onFocused }: CalendarProps) {
  const today = beijingTime(new Date()).split(' ')[0];
  const timeZone = 'Asia/Shanghai';
  const [selected, setSelected] = useState(today);
  const [month, setMonth] = useState(() => dayDate(`${today.slice(0, 7)}-01`));
  const [handoffEventId, setHandoffEventId] = useState<string>();
  const [eventSnapshot, setEventSnapshot] = useState<{range:string;items:calendar.CalendarEvent[];activity:calendar.CalendarActivity[]}|null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [loadError, setLoadError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState('');
  const [kind, setKind] = useState<'point' | 'range'>('point');
  const [starts, setStarts] = useState('');
  const [ends, setEnds] = useState('');
  const [description, setDescription] = useState('');
  const [location, setLocation] = useState('');
  const [formError, setFormError] = useState('');
  const pendingEventCreate = useRef<{key: string; requestId: string} | null>(null);
  const [deleting, setDeleting] = useState<calendar.CalendarEvent | null>(null);
  const [editingEvent, setEditingEvent] = useState<calendar.CalendarEvent | null>(null);
  const [taskDraft, setTaskDraft] = useState<CustomTaskDraft | null>(null);
  const [ending, setEnding] = useState<{ item: calendar.CalendarActivity; action: 'cancel' | 'finish' } | null>(null);
  const [focusItemId, setFocusItemId] = useState<string>();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const timer = window.setInterval(() => setNow(Date.now()), 15_000); return () => window.clearInterval(timer); }, []);
  const fileRef = useRef<HTMLInputElement>(null);
  const [selectedEventKey, setSelectedEventKey] = useState<string | null>(null);
  useEffect(() => { setSelectedEventKey(null); }, [selected]);

  const days = useMemo(() => {
    const first = new Date(month.getFullYear(), month.getMonth(), 1);
    const offset = (first.getDay() + 6) % 7;
    return Array.from({ length: 42 }, (_, i) => new Date(first.getFullYear(), first.getMonth(), 1 - offset + i));
  }, [month]);
  const start = new Date(`${dateKey(days[0])}T00:00:00+08:00`).toISOString();
  const end = new Date(`${dateKey(new Date(days[41].getFullYear(), days[41].getMonth(), days[41].getDate() + 1))}T00:00:00+08:00`).toISOString();

  const range=JSON.stringify([start,end,timeZone]);
  const currentSnapshot=eventSnapshot?.range===range?eventSnapshot:null;
  const events=useMemo(()=>currentSnapshot?.items??[],[currentSnapshot]);
  const activity=useMemo(()=>currentSnapshot?.activity??[],[currentSnapshot]);
  const activityByDay=useMemo(()=>{
    const map=new Map<string,calendar.CalendarActivity[]>();
    for(const item of activity){const key=activityDate(item);map.set(key,[...(map.get(key)??[]),item]);}
    return map;
  },[activity]);
  useEffect(() => {
    const item = !loadError ? events.find(event => eventKey(event) === selectedEventKey && onDay(event, dayDate(selected))) : undefined;
    onContextChange?.({ version: 1, page: 'thirdParty', calendar: {
      visible_month: dateKey(month).slice(0, 7), selected_date: selected, timezone: timeZone,
      ...(item ? { selected_event: { event_id: item.event_id, starts_at: item.starts_at } } : {}),
    } });
  }, [month, selected, selectedEventKey, events, loadError, timeZone, onContextChange]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError('');
    Promise.all([calendar.listEvents(start, end, timeZone), calendar.listActivity(start, end)]).then(([items, activity]) => {
      if (active) setEventSnapshot({range,items,activity});
    }).catch(error => {
      if (active) setLoadError(errorMessage(error));
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [start, end, timeZone, range, revision, refresh]);

  useEffect(() => {
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) { setOpen(false); setDeleting(null); setEnding(null); }
    };
    window.addEventListener('keydown', close);
    return () => window.removeEventListener('keydown', close);
  }, [busy]);

  const selectedEvents = events.filter(event => onDay(event, dayDate(selected)));
  const selectedActivity = activityByDay.get(selected) ?? [];
  const selectedSummary = summarize(selectedEvents, selectedActivity);
  // 日程与资金/任务事件合并，按发生时间排列；全天或跨日开始的日程排在当天最前。
  const dayStart = new Date(`${selected}T00:00:00+08:00`).getTime();
  const agenda: AgendaEntry[] = [
    ...selectedEvents.map(item => ({ at: item.all_day ? dayStart - 1 : Math.max(dayStart, new Date(item.starts_at).getTime()), event: item })),
    ...selectedActivity.map(item => ({ at: new Date(item.at).getTime(), activity: item })),
  ].sort((a, b) => a.at - b.at);
  const renderEvent = (item: calendar.CalendarEvent) => <li key={`event-${eventKey(item)}`} id={'calendar-event-' + eventKey(item)} tabIndex={-1}>
    <div className="calendar-event-meta"><span>{describeTime(item)}</span><small>日程 · {item.source === 'ics' ? '导入' : '手动'}{item.recurring ? ' · 重复' : ''}</small></div>
    <h3>{item.title}</h3>
    {eventDate(item) !== selected && <small>开始于 {eventDate(item)}</small>}
    {item.location && <p className="calendar-location">地点：{item.location}</p>}
    {item.description && <p className="calendar-description">{item.description}</p>}
    <div className="calendar-item-actions">
      {item.source === 'manual' && <button type="button" className="secondary" disabled={busy||loading||!!loadError} onClick={() => editEvent(item)}>修改</button>}
      <button className="calendar-delete" disabled={busy||loading||!!loadError} onClick={() => setDeleting(item)}>删除{item.recurring ? '整个重复日程' : '事件'}</button>
    </div>
  </li>;
  const selectDay = (key: string) => {
    setSelected(key);
    const d = dayDate(key);
    setMonth(current => current.getFullYear() === d.getFullYear() && current.getMonth() === d.getMonth() ? current : new Date(d.getFullYear(), d.getMonth(), 1));
  };
  const moveMonth = (offset: number) => {
    const next = new Date(month.getFullYear(), month.getMonth() + offset, 1);
    setMonth(next);
    setSelected(dateKey(next));
  };
  const add = () => {
    setEditingEvent(null); setMutation(undefined);
    setTitle(''); setKind('point'); setStarts(`${selected}T09:00`); setEnds(`${selected}T10:00`);
    setDescription(''); setLocation(''); setFormError(''); setOpen(true);
  };
  const editEvent = (item: calendar.CalendarEvent) => {
    setEditingEvent(item); setMutation(undefined);
    setTitle(item.title); setKind(item.ends_at ? 'range' : 'point');
    setStarts(beijingInput(new Date(item.starts_at))); setEnds(item.ends_at ? beijingInput(new Date(item.ends_at)) : '');
    setDescription(item.description); setLocation(item.location); setFormError(''); setOpen(true);
  };
  const closeForm = () => {
    if (pendingEventCreate.current) {
      pendingEventCreate.current = null;
      setRefresh(value => value + 1);
    }
    setOpen(false); setMutation(undefined); setEditingEvent(null);
  };
  const addTask = () => {
    const at = new Date(Math.max(Date.now() + 5 * 60_000, new Date(`${selected}T09:00:00+08:00`).getTime()));
    setTaskDraft({ description: '', scheduledAt: beijingInput(at), lockAmount: '', lockAccount: '' });
  };
  const changed = (message: string, fundsChanged = false) => {
    setNotice(message); setRefresh(value => value + 1);
    if (fundsChanged) onFundsChanged?.();
  };
  const latestTransfer = async (item: calendar.CalendarActivity, action: string) => {
    const task = await bank.getTask(item.task_id!);
    if (!task.allowed_actions.includes(action)) throw new Error('这笔定时转账的状态已变化，请刷新后查看');
    return task;
  };
  const runAction = async (item: calendar.CalendarActivity, action: ActivityAction) => {
    if (busy || !item.task_id) return;
    if (action === 'edit') {
      if (item.kind === 'custom_task') setTaskDraft({ taskId: item.task_id, description: item.title, scheduledAt: beijingInput(new Date(item.at)), lockAmount: '', lockAccount: '' });
      return;
    }
    // 取消、撤销和完成先请本人在确认窗口中再次确认。
    if ((action === 'cancel' || action === 'finish') && ending?.item !== item) { setEnding({ item, action }); return; }
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true); setNotice('');
    try {
      if (item.kind === 'custom_task') {
        if (action === 'start' || action === 'resume') {
          const started = await bank.startScheduledTask(item.task_id);
          if (!isCurrent()) return;
          onDispatch(started); changed('请在任务的 NOVA 对话中查看进度。');
        } else {
          const ended = action === 'finish' ? await bank.finishScheduledTask(item.task_id) : await bank.cancelScheduledTask(item.task_id);
          if (!isCurrent()) return;
          changed(`${action === 'finish' ? '任务已完成' : '任务已取消'}${ended.lock?.returned_fen ? `，${yuanText(ended.lock.returned_fen)} 已退回活期` : ''}。`, !!ended.lock);
        }
      } else if (action === 'cancel') {
        const latest = await latestTransfer(item, 'cancel');
        if (!isCurrent()) return;
        const result = await cancelTransfer(latest);
        if (!isCurrent()) return;
        changed(result.outcome === 'CANCELLED' ? '定时转账已撤销' : '撤销请求已提交，请稍后查看结果', true);
      }
    } catch (error) { if (isCurrent()) setNotice(errorMessage(error, '操作失败，请刷新后重试')); }
    finally { setBusy(false); setEnding(null); }
  };
  // NOVA 交给本页的定时任务：已创建的定位到对应日期，草稿则打开添加定时任务窗口。
  const focusTask = (taskId: string, scheduledAt: string) => {
    selectDay(beijingTime(scheduledAt).split(' ')[0]);
    setFocusItemId(taskId);
  };
  useManualPrefill(['scheduled'], ({ draft, task }) => {
    const scheduled = task as Partial<NovaChatScheduledTask>;
    if (scheduled.task) { focusTask(scheduled.task.task_id, scheduled.task.scheduled_at); return; }
    const fields = scheduled.card?.fields;
    const text = (value: unknown, fallback = '') => typeof value === 'string' ? value : fallback;
    const day = text(draft.day, fields?.run_date ?? ''), time = text(draft.start, fields?.run_time ?? '');
    setTaskDraft({ description: text(draft.description, fields?.description ?? ''), scheduledAt: day && time ? `${day}T${time.slice(0, 5)}` : '',
      lockAmount: text(draft.lockAmount, fenToYuanText(fields?.lock_amount_fen)), lockAccount: text(draft.lockAccount, fields?.lock_account_id ?? '') });
  });
  useEffect(() => {
    if (!focusRequest) return;
    let live = true;
    bank.scheduledTasks().then(items => {
      const task = items.find(item => item.task_id === focusRequest.taskId);
      if (!live) return;
      if (task) focusTask(task.task_id, task.scheduled_at);
      onFocused?.();
    }).catch(() => { if (live) onFocused?.(); });
    return () => { live = false; };
    // focusTask 只使用稳定的 setter。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusRequest, onFocused]);
  useEffect(() => {
    if (!focusItemId || loading || !currentSnapshot) return;
    const item = activity.find(entry => entry.task_id === focusItemId && activityDate(entry) === selected);
    if (item && focusWorkspaceTarget(`calendar-item-${item.item_id}`)) setFocusItemId(undefined);
  }, [focusItemId, activity, loading, currentSnapshot, selected]);
  // 人工接管：把 NOVA 中填写的日程内容填入本页新建事件表单。
  const [mutation,setMutation]=useState<{sessionId:string;task:NovaChatCalendarTask;edited:Record<string,string>}>();
  useManualPrefill(['calendar'], ({ draft, task, sessionId }) => {
    const text = (value: unknown) => typeof value === 'string' ? value : '';
    const created = task.event as calendar.CalendarEvent | null | undefined;
    const calendarTask=task as unknown as NovaChatCalendarTask;
    const target = calendarTask.targets?.[0];
    setMutation(undefined);
    if (created || calendarTask.status==='COMPLETED') {
      const day = created ? eventDate(created) : target?.starts_at_local.slice(0, 10);
      if (day) {
        selectDay(day);
        setHandoffEventId(created?.event_id ?? target?.event_id);
      }
      return;
    }
    const saved=calendarTask.card?.fields??calendarTask.prefill??{};
    const edited={...saved,...(draft.calendarFields as Record<string,string>|undefined)} as Record<string,unknown>;
    const day = text(draft.day??edited.start_date) || target?.starts_at_local.slice(0,10) || selected;
    const endDay = text(draft.endDay??edited.end_date) || day;
    const start = text(draft.start??edited.start_time), end = text(draft.end??edited.end_time);
    setTitle(text(draft.title??edited.title)); setDescription(text(draft.description??edited.description)); setLocation(text(draft.location??edited.location));
    setKind(end ? 'range' : 'point');
    setStarts(start?`${day}T${start}`:''); setEnds(end?`${endDay}T${end}`:'');
    if(sessionId && calendarTask.kind==='mutation' && calendarTask.card) {
      setMutation({sessionId,task:calendarTask,edited:Object.fromEntries(Object.entries(edited)
        .filter((entry):entry is [string,string]=>typeof entry[1]==='string'))});
    }
    selectDay(day); setFormError(''); setOpen(true);
  });
  useEffect(() => {
    if (!handoffEventId || loading || loadError || !currentSnapshot) return;
    const event = events.find(item => item.event_id === handoffEventId && onDay(item, dayDate(selected)));
    if (event) {
      const key = eventKey(event);
      setSelectedEventKey(key);
      const row = document.getElementById('calendar-event-' + key);
      if(focusWorkspaceTarget(row))setHandoffEventId(undefined);
    }
  }, [handoffEventId, events, loading, loadError, selected, currentSnapshot]);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    if (mutation?.task.card) {
      const {task,sessionId,edited}=mutation;
      const card=mutation.task.card;
      const values={...edited,title,location,description};
      const [startDay,startTime]=starts.split('T');
      const [endDay,endTime]=ends.split('T');
      const desired: Record<string,string>={...values,
        start_date:startDay||edited.start_date||'',start_time:startTime||edited.start_time||'',
        end_date:kind==='range'?(endDay||edited.end_date||''):'',
        end_time:kind==='range'?(endTime||edited.end_time||''):''};
      const keys=['title','description','location','start_date','start_time','end_date','end_time'] as const;
      const set: Record<string,string>={}, clear: string[]=[];
      for(const key of keys){
        if(desired[key]===(card.fields[key]??''))continue;
        if(desired[key])set[key]=desired[key];else clear.push(key);
      }
      setBusy(true);setFormError('');
      try {
        const changed=card.fields.action!=='delete' && (Object.keys(set).length||clear.length)
          ? await changeNovaTaskCard(sessionId,'calendar',task.entry_id,card.version,{set,clear}) : null;
        if(changed?.card){
          const latest=changed.calendar_tasks?.find(item=>item.entry_id===task.entry_id);
          if(latest?.card)setMutation({...mutation,task:latest});
        }
        await confirmNovaCalendarTask(sessionId,task.entry_id,changed?.card?.version??card.version);
        setMutation(undefined);setOpen(false);setRefresh(value=>value+1);setNotice('日程已更新');
      } catch (error) {setFormError(errorMessage(error));}
      finally {setBusy(false);}
      return;
    }
    const startDate = new Date(`${starts}:00+08:00`);
    const endDate = kind === 'range' ? new Date(`${ends}:00+08:00`) : null;
    if (!title.trim()) { setFormError('请输入事件名称'); return; }
    if (Number.isNaN(startDate.getTime()) || (endDate && (Number.isNaN(endDate.getTime()) || endDate <= startDate))) {
      setFormError('结束时间必须晚于开始时间'); return;
    }
    const matchesInput = (date: Date, input: string) => beijingInput(date) === input;
    if (!matchesInput(startDate, starts) || (endDate && !matchesInput(endDate, ends))) {
      setFormError('所选时间在当前时区不存在，请重新选择时间'); return;
    }
    setBusy(true); setFormError('');
    try {
      const values = { title: title.trim(), description, location, starts_at: startDate.toISOString(), ends_at: endDate?.toISOString() ?? null };
      if (editingEvent) await calendar.updateEvent(editingEvent.event_id, values);
      else {
        const key = JSON.stringify(values);
        if (pendingEventCreate.current?.key !== key) {
          pendingEventCreate.current = { key, requestId: crypto.randomUUID() };
        }
        await calendar.createEvent(values, pendingEventCreate.current.requestId);
        pendingEventCreate.current = null;
      }
      setOpen(false); setEditingEvent(null); selectDay(beijingTime(startDate).split(' ')[0]); setRefresh(value => value + 1); setNotice(editingEvent ? '事件已修改' : '事件已添加');
    } catch (error) {
      const status = (error as { response?: { status: number } })?.response?.status;
      if (pendingEventCreate.current && (!status || status === 408 || status >= 500)) {
        setFormError('保存结果暂时无法核对。保留当前内容，再点“保存事件”可核对原事件。');
      } else {
        pendingEventCreate.current = null;
        setFormError(errorMessage(error));
      }
    } finally { setBusy(false); }
  };
  const upload = async (file?: File) => {
    if (!file || busy) return;
    if (!file.name.toLowerCase().endsWith('.ics') || file.size === 0 || file.size > 2 * 1024 * 1024) {
      setNotice('请选择非空且不超过 2 MB 的 .ics 文件'); return;
    }
    setBusy(true); setNotice('');
    try {
      const result = await calendar.importCalendar(file, timeZone);
      setNotice(`导入完成：新增 ${result.created} 项，更新 ${result.updated} 项，跳过 ${result.skipped} 项相同日程。可切换日期查看。`);
      setRefresh(value => value + 1);
    } catch (error) { setNotice(errorMessage(error)); }
    finally { setBusy(false); }
  };
  const remove = async () => {
    if (!deleting || busy) return;
    setBusy(true);
    try {
      await calendar.deleteEvent(deleting.event_id);
      setDeleting(null); setRefresh(value => value + 1); setNotice('事件已删除');
    } catch (error) {
      // 日程已不在（例如刚在聊天任务卡中删除）：本人要的结果已经达成，刷新列表而不是报删除失败。
      if ((error as { response?: { status?: number } }).response?.status === 404) {
        setDeleting(null); setRefresh(value => value + 1); setNotice('该日程已不存在，可能已在聊天中删除，列表已刷新');
      } else setNotice(errorMessage(error));
    }
    finally { setBusy(false); }
  };

  return <section className="calendar-module">
    <div className="calendar-hero card">
      <div><h2>我的日历</h2></div>
      <div className="calendar-actions">
        <button className="secondary" disabled={busy} onClick={() => fileRef.current?.click()}>{busy && !open && !deleting ? '正在导入…' : '导入 .ics'}</button>
        <button disabled={busy} onClick={add}>＋ 添加事件</button>
        <button disabled={busy} onClick={addTask}>＋ 添加定时任务</button>
        <input ref={fileRef} type="file" accept=".ics,text/calendar" hidden aria-label="上传日历文件" onChange={event => {
          const file = event.target.files?.[0]; event.target.value = ''; void upload(file);
        }} />
      </div>
    </div>
    {notice && <p className="notice" role="status">{notice}</p>}
    {loadError && <div className="calendar-error" role="alert"><span>{loadError}</span><button className="secondary" onClick={() => setRefresh(value => value + 1)}>重试</button></div>}
    <div className="calendar-layout">
      <section className="card calendar-month" aria-label="月历" aria-busy={loading}>
        <div className="calendar-toolbar">
          <h2>{month.getFullYear()} 年 {month.getMonth() + 1} 月</h2>
          <div className="calendar-actions"><button className="secondary" aria-label="上个月" onClick={() => moveMonth(-1)}>‹</button><button className="secondary" onClick={() => selectDay(today)}>今天</button><button className="secondary" aria-label="下个月" onClick={() => moveMonth(1)}>›</button></div>
        </div>
        <div className="calendar-weekdays">{['一', '二', '三', '四', '五', '六', '日'].map(d => <span key={d}>周{d}</span>)}</div>
        <div className="calendar-days">
          {days.map(day => {
            const key = dateKey(day);
            const summary = summarize(events.filter(event => onDay(event, day)), activityByDay.get(key) ?? []);
            const label = [`${key}`, `${summary.events} 个日程`, `${summary.tasks} 个任务`,
              summary.actual !== null ? `资金流动 ${signed(summary.actual)}` : '',
              summary.expected !== null ? `预计变动 ${signed(summary.expected)}` : ''].filter(Boolean).join('，');
            const any = summary.events || summary.tasks || summary.actual !== null || summary.expected !== null;
            return <button key={key} aria-label={label} title={label} aria-pressed={selected === key} className={`calendar-day ${day.getMonth() !== month.getMonth() ? 'outside' : ''} ${selected === key ? 'selected' : ''} ${key === today ? 'today' : ''}`} onClick={() => selectDay(key)}>
              <span className="calendar-day-number">{day.getDate()}</span>
              {(summary.events > 0 || summary.tasks > 0) && <span className="calendar-day-counts">
                {summary.events > 0 && <span className="calendar-count event">{summary.events} 日程</span>}
                {summary.tasks > 0 && <span className="calendar-count task">{summary.tasks} 任务</span>}
              </span>}
              {summary.expected !== null && <span className="calendar-flow expected">{compact(summary.expected)}</span>}
              {summary.actual !== null && <span className="calendar-day-money">
                <span className={`calendar-flow ${flowTone(summary.actual)}`}>{compact(summary.actual)}</span>
              </span>}
              {any && <span className="calendar-mobile-dot" />}
            </button>;
          })}
        </div>
        <p className="hint calendar-footnote calendar-legend"><span className="calendar-flow in">+ 净流入</span><span className="calendar-flow out">- 净流出</span><span className="calendar-flow expected">预计变动（订阅、已确认的定时转账）</span><span>显示时区：{timeZone}</span></p>
      </section>
      <div className="calendar-side">
      <aside className="card calendar-agenda">
        <div className="calendar-agenda-heading"><h2>{dayDate(selected).toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'long' })}</h2>
          <span className="calendar-refresh-status" role="status">{currentSnapshot&&loading?'正在更新…':currentSnapshot&&loadError?'上次日程':''}</span>
        </div>
        <label>选择日期<input aria-label="选择日历日期" type="date" value={selected} onChange={event => { if (event.target.value) selectDay(event.target.value); }} /></label>
        {currentSnapshot && agenda.length > 0 && <p className="calendar-day-summary">
          <span>{selectedSummary.events} 个日程</span><span>{selectedSummary.tasks} 个任务</span>
          {selectedSummary.actual !== null && <span className={`calendar-flow ${flowTone(selectedSummary.actual)}`}>资金流动 {signed(selectedSummary.actual)}</span>}
          {selectedSummary.expected !== null && <span className="calendar-flow expected">预计变动 {signed(selectedSummary.expected)}</span>}
        </p>}
        {!currentSnapshot&&loading ? <p className="hint" role="status">正在加载日程…</p> : !currentSnapshot&&loadError ? <p className="hint">日程未能加载，请重试。</p> : agenda.length === 0 ? <div className="calendar-empty"><strong>当天没有日程和资金变动</strong><button className="secondary" disabled={busy} onClick={add}>添加当天事件</button></div> :
          <ul className="calendar-event-list">{agenda.map(entry => 'event' in entry ? renderEvent(entry.event) : <ActivityRow key={entry.activity.item_id} item={entry.activity} now={now} disabled={busy||loading||!!loadError} onAction={(item, action) => void runAction(item, action)} />)}</ul>}
      </aside>
      </div>
    </div>
    {open && <Modal scope="third-party" className="calendar-modal" role="dialog" aria-modal="true" aria-labelledby="calendar-form-title"
      onDismiss={closeForm} dismissDisabled={busy}
      dismissLabel={mutation||editingEvent?'关闭日程窗口':'关闭添加事件'}>
      <section className="card"><div className="calendar-toolbar"><h2 id="calendar-form-title">
        {mutation?.task.action==='modify'||editingEvent?'修改日程':mutation?.task.action==='delete'?'删除日程':'添加事件'}</h2></div>
        <form onSubmit={save}>
          {!!mutation?.task.targets?.length && <ul className="history">
            {mutation.task.targets.map(target=><li key={target.event_id}><span>{target.title}</span><small>{target.starts_at_local}{target.recurring?' · 整个重复日程':''}</small></li>)}
          </ul>}
          {mutation?.task.action!=='delete' && <>
          <label>事件名称<input autoFocus required={mutation?.task.action!=='modify'} maxLength={200} value={title} placeholder="例如：生日、取蛋糕、朋友聚餐" onChange={e => setTitle(e.target.value)} /></label>
          <fieldset className="calendar-kind"><legend>时间安排</legend><label><input type="radio" name="event-kind" checked={kind === 'point'} onChange={() => setKind('point')} />时间点</label><label><input type="radio" name="event-kind" checked={kind === 'range'} onChange={() => setKind('range')} />时间段</label></fieldset>
          <label>{kind === 'point' ? '事件时间' : '开始时间'}<input type="datetime-local" required={mutation?.task.action!=='modify'} value={starts} onChange={e => setStarts(e.target.value)} /></label>
          {kind === 'range' && <label>结束时间<input type="datetime-local" required={mutation?.task.action!=='modify'} min={starts} value={ends} onChange={e => setEnds(e.target.value)} /></label>}
          <label>地点（可选）<input maxLength={500} value={location} onChange={e => setLocation(e.target.value)} /></label>
          <label>备注（可选）<textarea rows={3} maxLength={10000} value={description} onChange={e => setDescription(e.target.value)} /></label>
          <p className="hint">按 {mutation?.task.timezone??timeZone} 保存。时间段可以跨越不同日期。</p>
          </>}
          {formError && <p className="error" role="alert">{formError}</p>}
          <div className="calendar-actions"><button type="button" className="secondary" disabled={busy} onClick={closeForm}>取消</button><button disabled={busy} type="submit">{busy ? '正在处理…' : mutation?.task.action==='delete'?'确认删除':'保存事件'}</button></div>
        </form>
      </section>
    </Modal>}
    {deleting && <Modal scope="third-party" className="calendar-modal" role="dialog" aria-modal="true" aria-labelledby="calendar-delete-title"
      onDismiss={() => setDeleting(null)} dismissDisabled={busy}><section className="card confirmation-summary"><h2 id="calendar-delete-title">删除{deleting.recurring ? '整个重复日程' : '事件'}？</h2><ConfirmationHeading title={deleting.title} />{deleting.recurring && <p className="confirmation-meta">此操作会删除该日程的所有日期安排。</p>}<div className="confirmation-actions"><button className="secondary" disabled={busy} onClick={() => setDeleting(null)}>取消</button><button disabled={busy} onClick={remove}>{busy ? '正在删除…' : '确认删除'}</button></div></section></Modal>}
    {ending && <Modal scope="third-party" className="calendar-modal" role="dialog" aria-modal="true" aria-labelledby="calendar-end-title"
      onDismiss={() => setEnding(null)} dismissDisabled={busy}><section className="card confirmation-summary">
      <h2 id="calendar-end-title">{ending.action === 'finish' ? '完成这个定时任务？' : ending.item.kind === 'scheduled_transfer' ? '撤销这笔定时转账？' : '取消这个定时任务？'}</h2>
      <ConfirmationHeading title={ending.item.title} />
      <p className="confirmation-meta">{ending.item.kind === 'scheduled_transfer' ? '撤销后这笔转账不会执行，已确认的计划作废。'
        : ending.item.lock?.status === 'HELD' ? '任务结束后，锁定资金中未用完的部分退回活期。' : '任务结束后不能再开始执行。'}</p>
      <div className="confirmation-actions"><button className="secondary" disabled={busy} onClick={() => setEnding(null)}>返回</button>
        <button disabled={busy} onClick={() => void runAction(ending.item, ending.action)}>{busy ? '正在处理…' : ending.action === 'finish' ? '确认完成' : ending.item.kind === 'scheduled_transfer' ? '确认撤销' : '确认取消'}</button></div>
    </section></Modal>}
    {taskDraft && <CustomTaskDialog draft={taskDraft} accounts={accounts} onClose={() => setTaskDraft(null)} onGoTransfer={() => { setTaskDraft(null); onGoTransfer(); }}
      onSaved={(message, day, funds) => { setTaskDraft(null); selectDay(day); changed(message, funds); }} />}
  </section>;
}
import { ConfirmationHeading } from '../ConfirmationSummary';
