import {focusWorkspaceTarget} from '../../utils/workspaceFocus';
import Modal from '../Modal';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import * as calendar from '../../services/calendar';
import {changeNovaTaskCard,confirmNovaCalendarTask,type NovaChatCalendarTask,type NovaPageContext} from '../../services/nova';
import { beijingTime, beijingInput } from '../../utils/time';
import './styles.css';
import { useManualPrefill } from '../../services/manualPrefill';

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

function errorMessage(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: string | { message?: string } | { msg?: string }[] } } })?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail[0]?.msg || '请检查事件信息';
  if (detail?.message) return detail.message;
  return error instanceof Error ? error.message : '日历暂时不可用，请稍后重试';
}

export default function Calendar({ revision, onContextChange, scheduledTasks }: {
  revision: number;
  onContextChange?: (context: NovaPageContext) => void;
  scheduledTasks: ReactNode;
}) {
  const today = beijingTime(new Date()).split(' ')[0];
  const timeZone = 'Asia/Shanghai';
  const [selected, setSelected] = useState(today);
  const [month, setMonth] = useState(() => dayDate(`${today.slice(0, 7)}-01`));
  const [handoffEventId, setHandoffEventId] = useState<string>();
  const [eventSnapshot, setEventSnapshot] = useState<{range:string;items:calendar.CalendarEvent[]}|null>(null);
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
  const [deleting, setDeleting] = useState<calendar.CalendarEvent | null>(null);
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
    calendar.listEvents(start, end, timeZone).then(items => {
      if (active) setEventSnapshot({range,items});
    }).catch(error => {
      if (active) setLoadError(errorMessage(error));
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [start, end, timeZone, range, revision, refresh]);

  useEffect(() => {
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) { setOpen(false); setDeleting(null); }
    };
    window.addEventListener('keydown', close);
    return () => window.removeEventListener('keydown', close);
  }, [busy]);

  const selectedEvents = events.filter(event => onDay(event, dayDate(selected)));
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
    setTitle(''); setKind('point'); setStarts(`${selected}T09:00`); setEnds(`${selected}T10:00`);
    setDescription(''); setLocation(''); setFormError(''); setOpen(true);
  };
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
      await calendar.createEvent({ title: title.trim(), description, location, starts_at: startDate.toISOString(), ends_at: endDate?.toISOString() ?? null });
      setOpen(false); selectDay(beijingTime(startDate).split(' ')[0]); setRefresh(value => value + 1); setNotice('事件已添加');
    } catch (error) { setFormError(errorMessage(error)); }
    finally { setBusy(false); }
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
    } catch (error) { setNotice(errorMessage(error)); }
    finally { setBusy(false); }
  };

  return <section className="calendar-module">
    <div className="calendar-hero card">
      <div><h2>我的日历</h2></div>
      <div className="calendar-actions">
        <button className="secondary" disabled={busy} onClick={() => fileRef.current?.click()}>{busy && !open && !deleting ? '正在导入…' : '导入 .ics'}</button>
        <button disabled={busy} onClick={add}>＋ 添加事件</button>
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
            const items = events.filter(event => onDay(event, day));
            return <button key={key} aria-label={`${key}，${items.length} 个事件`} aria-pressed={selected === key} className={`calendar-day ${day.getMonth() !== month.getMonth() ? 'outside' : ''} ${selected === key ? 'selected' : ''} ${key === today ? 'today' : ''}`} onClick={() => selectDay(key)}>
              <span className="calendar-day-number">{day.getDate()}</span>
              {items.slice(0, 2).map(item => <span className={`calendar-chip ${item.source}`} key={eventKey(item)}>{item.all_day ? '全天' : timeText(item.starts_at)} {item.title}</span>)}
              {items.length > 2 && <small>还有 {items.length - 2} 项</small>}
              {items.length > 0 && <span className="calendar-mobile-dot" />}
            </button>;
          })}
        </div>
        <p className="hint calendar-footnote">显示时区：{timeZone} · 导入的全天事件按原日期显示</p>
      </section>
      <div className="calendar-side">
      <aside className="card calendar-agenda">
        <div className="calendar-agenda-heading"><h2>{dayDate(selected).toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'long' })}</h2>
          <span className="calendar-refresh-status" role="status">{currentSnapshot&&loading?'正在更新…':currentSnapshot&&loadError?'上次日程':''}</span>
        </div>
        <label>选择日期<input aria-label="选择日历日期" type="date" value={selected} onChange={event => { if (event.target.value) selectDay(event.target.value); }} /></label>
        {!currentSnapshot&&loading ? <p className="hint" role="status">正在加载日程…</p> : !currentSnapshot&&loadError ? <p className="hint">日程未能加载，请重试。</p> : selectedEvents.length === 0 ? <div className="calendar-empty"><strong>当天没有日程</strong><button className="secondary" disabled={busy} onClick={add}>添加当天事件</button></div> :
          <ul className="calendar-event-list">{selectedEvents.map(item => <li key={eventKey(item)} id={'calendar-event-' + eventKey(item)} tabIndex={-1}>
            <div className="calendar-event-meta"><span>{describeTime(item)}</span><small>{item.source === 'ics' ? '导入' : '手动'}{item.recurring ? ' · 重复' : ''}</small></div>
            <h3>{item.title}</h3>
            {eventDate(item) !== selected && <small>开始于 {eventDate(item)}</small>}
            {item.location && <p className="calendar-location">地点：{item.location}</p>}
            {item.description && <p className="calendar-description">{item.description}</p>}
            <button className="calendar-delete" disabled={busy||loading||!!loadError} onClick={() => setDeleting(item)}>删除{item.recurring ? '整个重复日程' : '事件'}</button>
          </li>)}</ul>}
      </aside>
      {scheduledTasks}
      </div>
    </div>
    {open && <Modal scope="third-party" className="calendar-modal" role="dialog" aria-modal="true" aria-labelledby="calendar-form-title"
      onDismiss={() => {setOpen(false);setMutation(undefined);}} dismissDisabled={busy}
      dismissLabel={mutation?'关闭日程窗口':'关闭添加事件'}>
      <section className="card"><div className="calendar-toolbar"><h2 id="calendar-form-title">
        {mutation?.task.action==='modify'?'修改日程':mutation?.task.action==='delete'?'删除日程':'添加事件'}</h2></div>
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
          <div className="calendar-actions"><button type="button" className="secondary" disabled={busy} onClick={() => {setOpen(false);setMutation(undefined);}}>取消</button><button disabled={busy} type="submit">{busy ? '正在处理…' : mutation?.task.action==='delete'?'确认删除':'保存事件'}</button></div>
        </form>
      </section>
    </Modal>}
    {deleting && <Modal scope="third-party" className="calendar-modal" role="dialog" aria-modal="true" aria-labelledby="calendar-delete-title"
      onDismiss={() => setDeleting(null)} dismissDisabled={busy}><section className="card confirmation-summary"><h2 id="calendar-delete-title">删除{deleting.recurring ? '整个重复日程' : '事件'}？</h2><ConfirmationHeading title={deleting.title} />{deleting.recurring && <p className="confirmation-meta">此操作会删除该日程的所有日期安排。</p>}<div className="confirmation-actions"><button className="secondary" disabled={busy} onClick={() => setDeleting(null)}>取消</button><button disabled={busy} onClick={remove}>{busy ? '正在删除…' : '确认删除'}</button></div></section></Modal>}
  </section>;
}
import { ConfirmationHeading } from '../ConfirmationSummary';
