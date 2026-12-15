import { clearRouteReads, routeRead } from '../services/routeRead'
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, MapPin, Plus, Search, Users, X } from "lucide-react";
import { CalendarError, calendarApi, type CalendarInfo, type MyClub, type Occurrence, type SessionMedia } from "../calendar/api";
import { addDays, coversDay, lastDay, matches, monthWindow, overlapsMonth, parisToday, sortOccurrences, sourceOf, spanDays, validDate } from "../calendar/model";
import { useCalendarStrings, type CalendarContext } from "../calendar/useStrings";
import { DayMedia, MediaIcon, useSessionMedia } from "../calendar/SessionMedia";
import EventRow from "../calendar/EventRow";
import OccurrenceView from "../calendar/OccurrenceView";
import EventForm, { OccurrenceForm } from "../calendar/EventForm";
import ScheduleEditor from "../calendar/ScheduleEditor";
import ClubAdmin from "../calendar/ClubAdmin";
import MeetResults from "../calendar/MeetResults";
import PageLoading from "../components/PageLoading";
import { Segmented } from "../components/code-analysis/parts";
import "../components/code-analysis/codeAnalysis.css";
import "./calendar.css";
import { MobileShellActions } from "../navigation/mobileShellActions";

type Window = Occurrence[] | "failed" | "incomplete";
const HORIZON_DAYS = 92; // the API serves at most 100 days per window

const utc = (d: string) => new Date(`${d}T12:00:00Z`);
const iso = (d: string) => `${d}T00:00:00Z`;
const daysBetween = (a: string, b: string) => Math.round((utc(b).getTime() - utc(a).getTime()) / 86_400_000);
const parisTime = (d: Date) => new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "Europe/Paris" }).format(d);
const weekStart = (d: string) => addDays(d, -((utc(d).getUTCDay() + 6) % 7));

const calendarAccess = routeRead('calendar:access', () => Promise.all([calendarApi.me(), calendarApi.calendars()]))

/** Occurrences of one UTC window, refetched on `revision` without blanking what is shown. */
function useWindow(from: string | null, to: string | null, revision: number): Window | null {
  const [state, setState] = useState<{ key: string; data: Window } | null>(null);
  const key = from && to ? `${from}|${to}` : "";
  const windowKey = 'calendar:window:' + key
  const read = (signal?: AbortSignal) => routeRead(windowKey, () => calendarApi.occurrences(from!, to!, signal))
  useEffect(() => {
    if (!from || !to) return;
    const controller = new AbortController();
    const request = read(controller.signal)
    let pending = true
    request.load()
      .then((items) => { if (!controller.signal.aborted) setState({ key, data: items }) })
      .catch((error) => {
        if (!controller.signal.aborted) setState({ key, data: error instanceof CalendarError && error.code === "incomplete_occurrences" ? "incomplete" : "failed" });
      }).finally(() => { pending = false })
    return () => {
      if (pending) request.invalidate()
      controller.abort()
    }
  }, [key, revision]);
  return state && state.key === key ? state.data : key ? read().peek() ?? null : null;
}

export default function Calendar() {
  const { t, lang } = useCalendarStrings();
  const [query, setQuery] = useSearchParams();
  const location = useLocation();
  const path = useParams()["*"] || "";
  const [now, setNow] = useState(() => new Date());
  const [revision, setRevision] = useState(0);
  const [me, setMe] = useState<MyClub[] | null>(() => calendarAccess.peek()?.[0].clubs ?? null);
  const [calendars, setCalendars] = useState<CalendarInfo[]>(() => calendarAccess.peek()?.[1].items ?? []);
  const [searching, setSearching] = useState(false);
  const [answers, setAnswers] = useState<Record<number, boolean>>({});
  const [interestAnswers, setInterestAnswers] = useState<Record<number, "interested" | null>>({});
  const [answerBusy, setAnswerBusy] = useState(false);
  const [answerError, setAnswerError] = useState(false);
  const [monthDirection, setMonthDirection] = useState<"next" | "previous" | null>(null);
  const refresh = useCallback(() => { clearRouteReads('calendar:'); setAnswers({}); setInterestAnswers({}); setRevision((r) => r + 1); }, []);

  useEffect(() => {
    const tick = () => setNow(new Date());
    const timer = window.setInterval(tick, 60_000);
    // Refresh on focus: another account or device may have changed events.
    const focus = () => { tick(); refresh(); };
    window.addEventListener("focus", focus);
    return () => { window.clearInterval(timer); window.removeEventListener("focus", focus); };
  }, [refresh]);

  useEffect(() => {
    let active = true
    calendarAccess.load()
      .then(([mine, cals]) => { if (active) { setMe(mine.clubs); setCalendars(cals.items) } })
      .catch(() => { if (active) { setMe([]); setCalendars([]) } })
    return () => { active = false }
  }, [revision]);

  const today = parisToday(now);
  const date = validDate(query.get("date") || "") ? query.get("date")! : today;
  const month = date.slice(0, 7);
  const source = query.get("source") || "";
  const q = query.get("q") || "";
  const view = query.get("view") === "month" ? "month" : "upcoming";
  const showPast = query.get("past") === "1";

  const monthRange = monthWindow(month);
  const outsideOnly = view === "month" && query.get("media") === "outside" && !source && !q.trim();
  const mediaOnly = view === "month" && ["1", "outside"].includes(query.get("media") ?? "");
  const monthMedia = useSessionMedia(monthRange.from.slice(0, 10), monthRange.to.slice(0, 10), revision);
  const recentStart = addDays(today, -HORIZON_DAYS);
  const recentMedia = useSessionMedia(view === "month" ? "" : showPast ? recentStart : today, addDays(today, 1), revision);
  const mediaError = <p role="alert" className="cal-notice">{t.mediaFailed} <button type="button" className="ca-pill" onClick={refresh}>{t.retry}</button></p>;
  const monthData = useWindow(monthRange.from, monthRange.to, revision);
  const upcomingData = useWindow(iso(addDays(today, -1)), iso(addDays(today, HORIZON_DAYS)), revision);
  const pastData = useWindow(showPast ? iso(addDays(today, -HORIZON_DAYS)) : null, showPast ? iso(today) : null, revision);

  // Rows pop in once, on the first paint; later changes never replay the entrance.
  const ready = me !== null && Array.isArray(view === "month" ? monthData : upcomingData);
  const [intro, setIntro] = useState(!ready);
  useEffect(() => {
    if (!ready || !intro) return;
    const timer = window.setTimeout(() => setIntro(false), 900);
    return () => window.clearTimeout(timer);
  }, [ready, intro]);

  const update = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(query);
    if (outsideOnly && (changes.q || changes.source)) next.set("media", "1");
    for (const [key, value] of Object.entries(changes)) if (value) next.set(key, value); else next.delete(key);
    setQuery(next, { replace: true });
  };
  const changeMonth = (offset: number) => {
    setMonthDirection(offset > 0 ? "next" : "previous");
    const d = utc(`${month}-01`);
    d.setUTCMonth(d.getUTCMonth() + offset);
    const first = d.toISOString().slice(0, 10);
    update({ date: first.slice(0, 7) === today.slice(0, 7) ? today : first });
  };

  const withAnswers = (items: Occurrence[]) => items.map((o) => {
    const patch: Partial<Occurrence> = {};
    if (o.id in answers) patch.my_absence_reported = answers[o.id];
    if (o.id in interestAnswers) patch.my_interest = interestAnswers[o.id];
    return o.id in answers || o.id in interestAnswers ? { ...o, ...patch } : o;
  });
  const keep = (o: Occurrence) => (!source || sourceOf(o) === source) && matches(o, q);
  const upcoming = useMemo(() => Array.isArray(upcomingData)
    ? sortOccurrences(withAnswers(upcomingData).filter((o) => lastDay(o) >= today && keep(o))) : [],
  [upcomingData, answers, interestAnswers, today, source, q]);
  const past = useMemo(() => Array.isArray(pastData)
    ? sortOccurrences(withAnswers(pastData).filter((o) => lastDay(o) < today && keep(o))) : [],
  [pastData, answers, interestAnswers, today, source, q]);
  const filtered = !!source || !!q.trim();
  const bySession = useMemo(() => new Map(monthMedia?.items.map(m => [m.session_id, m])), [monthMedia]);
  const inMonth = useMemo(() => !outsideOnly && Array.isArray(monthData)
    ? sortOccurrences(withAnswers(monthData).filter(o => overlapsMonth(o, month) && keep(o))) : [],
  [monthData, answers, interestAnswers, month, source, q, outsideOnly]);

  // The grid uses the recording day even if a linked event is rescheduled.
  // Its detail page can still resolve the session by ID across month boundaries.
  const mediaFor = (o: Occurrence, day: string) => {
    const item = bySession.get(o.shared_session_id ?? -1);
    return item?.date === day ? item : undefined;
  };

  // A date alone never establishes an event link. Media without a visible
  // match stays independently accessible unless filtering by event attributes.
  const dayContent = (day: string) => {
    const list = inMonth.filter(o => coversDay(o, day) && (!mediaOnly || mediaFor(o, day)));
    const linked = list.flatMap(o => mediaFor(o, day) ?? []);
    const extra = filtered || !Array.isArray(monthData) ? [] : monthMedia?.items.filter(m =>
      m.date === day && (!outsideOnly || m.standalone) && !linked.includes(m)) ?? [];
    return { list, extra, media: [...new Set([...linked, ...extra])] };
  };
  const selected = dayContent(date);
  const daySheetRef = useRef<HTMLElement>(null);
  const scrollToDay = useCallback(() => {
    const sheet = daySheetRef.current;
    if (!sheet || window.innerWidth >= 1024) return;
    const rect = sheet.getBoundingClientRect();
    const available = window.innerHeight - 94;
    const overflow = rect.height > available - 16 ? rect.top - 16 : rect.bottom - available;
    if (overflow > 0) window.scrollBy({ top: overflow, behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }, []);
  const revealDay = useRef(Boolean(location.state?.revealDay));
  useEffect(() => {
    if (!ready || !revealDay.current || !monthMedia || !Array.isArray(monthData) || view !== "month") return;
    const frame = requestAnimationFrame(() => {
      revealDay.current = false;
      scrollToDay();
    });
    return () => cancelAnimationFrame(frame);
  }, [date, monthMedia, monthData, view, ready, scrollToDay]);
  const pendingFocusDayRef = useRef<string | null>(null);
  useEffect(() => {
    const target = pendingFocusDayRef.current;
    if (!target || !Array.isArray(monthData)) return;
    const btn = document.querySelector<HTMLButtonElement>(`button[data-cal-day="${target}"]`);
    if (btn) {
      btn.focus();
      pendingFocusDayRef.current = null;
    }
  }, [month, monthData, date]);
  const ctx: CalendarContext = { me: me ?? [], calendars, refresh };
  const search = location.search;

  const answer = (o: Occurrence) => {
    if (answerBusy) return;
    setAnswerBusy(true);
    const next = !o.my_absence_reported;
    setAnswers((a) => ({ ...a, [o.id]: next }));
    setAnswerError(false);
    calendarApi.setAbsence(o.id, next).then(refresh).catch(() => {
      setAnswers((a) => { const { [o.id]: _drop, ...rest } = a; return rest; });
      setAnswerError(true);
    }).finally(() => setAnswerBusy(false));
  };
  const toggleJoin = (o: Occurrence) => {
    if (answerBusy) return;
    setAnswerBusy(true);
    const next = o.my_interest === "interested" ? null : "interested";
    setInterestAnswers((a) => ({ ...a, [o.id]: next }));
    setAnswerError(false);
    calendarApi.setInterest(o.id, next).then(refresh).catch(() => {
      setInterestAnswers((a) => { const { [o.id]: _drop, ...rest } = a; return rest; });
      setAnswerError(true);
    }).finally(() => setAnswerBusy(false));
  };

  const head = (children?: React.ReactNode) => (
    <div className="cal-head">{children}<span className="cal-head-fill" /><MobileShellActions /></div>
  );

  // ---- Sub-pages -------------------------------------------------------------
  let content: React.ReactNode;
  const occMatch = path.match(/^o\/(\d+)(\/edit)?$/);
  const scheduleMatch = path.match(/^o\/(\d+)\/schedule$/);
  const editMatch = path.match(/^e\/(\d+)\/edit$/);
  const clubMatch = path.match(/^club\/(\d+)$/);
  const resultsMatch = path.match(/^e\/(\d+)\/results$/);
  if (path === "new") content = <div className="calendar-legacy"><EventForm ctx={ctx} defaultDate={date} /></div>;
  else if (editMatch) content = <div className="calendar-legacy"><EventForm ctx={ctx} eventId={Number(editMatch[1])} defaultDate={date} /></div>;
  else if (scheduleMatch) content = <div className="calendar-legacy"><ScheduleEditor ctx={ctx} occurrenceId={Number(scheduleMatch[1])} /></div>;
  else if (occMatch && occMatch[2]) content = <div className="calendar-legacy"><OccurrenceForm ctx={ctx} occurrenceId={Number(occMatch[1])} /></div>;
  else if (occMatch) {
    const id = Number(occMatch[1]);
    content = (
      <div className="cal-detail-layout">
        <aside className="cal-detail-agenda" aria-label={t.upcoming}>
          {upcoming.slice(0, 12).map((o) => <EventRow key={o.id} o={o} today={today} search={search} selected={o.id === id} />)}
        </aside>
        <OccurrenceView ctx={ctx} occurrenceId={id} />
      </div>
    );
  } else if (resultsMatch) content = <MeetResults key={resultsMatch[1]} eventId={Number(resultsMatch[1])} />;
  else if (clubMatch) content = <div className="calendar-legacy"><ClubAdmin ctx={ctx} clubId={Number(clubMatch[1])} /></div>;
  else if (path) content = <p role="alert">{t.unavailable}</p>;

  if (content) {
    return (
      <section className="ca calendar-page cal-sub">
        <div className="sm:hidden">{head(<Link className="ca-back" to={`/calendar${search}`}><ArrowLeft size={16} aria-hidden="true" />{t.title}</Link>)}</div>
        {content}
      </section>
    );
  }

  // ---- Main page -------------------------------------------------------------
  const failed = (view === "month" ? monthData : upcomingData);
  const fmtDay = (d: string, o: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(lang, { ...o, timeZone: "UTC" }).format(utc(d));
  const weekLabel = (w: string) => {
    const current = weekStart(today);
    if (w === current) return t.thisWeek;
    if (w === addDays(current, 7)) return t.nextWeek;
    const end = addDays(w, 6);
    return t.dateRange(fmtDay(w, w.slice(5, 7) === end.slice(5, 7) ? { day: "numeric" } : { day: "numeric", month: "short" }), fmtDay(end, { day: "numeric", month: "short" }));
  };
  const agendaMedia = recentMedia?.items ?? [];
  const agendaDay = (o: Occurrence) => o.local_date < today && lastDay(o) >= today ? today : o.local_date;
  const eventSessions = new Map([...past, ...upcoming].map(o => [o.shared_session_id, agendaDay(o)]));
  const otherMedia = filtered ? [] : agendaMedia.filter(m => eventSessions.get(m.session_id) !== m.date);
  const pastExtras = otherMedia.filter(m => m.date >= recentStart && m.date < today);
  const todayExtras = otherMedia.filter(m => m.date === today);
  const agenda = (items: Occurrence[], extras: SessionMedia[]) => {
    const weeks = new Map<string, Map<string, Occurrence[]>>();
    for (const o of items) {
      const day = agendaDay(o);
      const w = weekStart(day);
      if (!weeks.has(w)) weeks.set(w, new Map());
      const days = weeks.get(w)!;
      days.set(day, [...(days.get(day) ?? []), o]);
    }
    for (const { date: day } of extras) {
      const w = weekStart(day);
      if (!weeks.has(w)) weeks.set(w, new Map());
      const days = weeks.get(w)!;
      if (!days.has(day)) days.set(day, []);
    }
    let index = 0;
    return [...weeks].sort(([a], [b]) => a.localeCompare(b)).map(([w, days]) => (
      <section key={w} className="cal-week" aria-label={weekLabel(w)}>
        <h2 className="cal-week-h">{weekLabel(w)}</h2>
        {[...days].sort(([a], [b]) => a.localeCompare(b)).map(([day, list]) => (
          <div key={day} className="cal-day">
            <time className={`cal-day-tile${day === today ? " is-today" : ""}`} dateTime={day} aria-current={day === today ? "date" : undefined}>
              <b>{Number(day.slice(8))}</b><span>{fmtDay(day, { weekday: "short" }).replace(".", "")}</span>
            </time>
            <div className="cal-day-events">
              {list.map(o => <EventRow key={o.id} o={o} today={today} search={search}
                media={agendaMedia.find(m => m.session_id === o.shared_session_id && m.date === day)} pop={intro} index={index++} />)}
              <DayMedia items={extras.filter(m => m.date === day)} hasEvents={list.length > 0} />
            </div>
          </div>
        ))}
      </section>
    ));
  };

  const next = upcoming.find((o) => o.status !== "cancelled" && o.event.status === "published" && !o.is_all_day
    && (o.local_date > today || (o.local_end ?? "") > parisTime(now)));
  const nextCard = next && (() => {
    const n = daysBetween(today, next.local_date);
    const group = next.event.calendar_kind === "group" ? next.event.calendar_name : null;
    const isOpen = !!next.open_access;
    const isJoined = isOpen && next.my_interest === "interested";
    return (
      <div className={`cal-next cal-src-${sourceOf(next)}${isOpen ? " is-open" : ""}${isJoined ? " is-joined" : ""}${intro ? " ca-pop" : ""}`}>
        <Link className="cal-next-link" to={`/calendar/o/${next.id}${search}`}>
          <span className="cal-next-top">
            <span className="cal-tag"><i className={`cal-dot${isOpen && !isJoined ? " is-open" : ""}`} />{t.nextUp}{group && !next.event.title.toLocaleLowerCase().includes(group.toLocaleLowerCase()) ? ` · ${group}` : ""}</span>
            <span className="cal-count">{n === 0 ? t.today : t.inDays(n)}</span>
          </span>
          <span className="cal-next-title">{next.event.title}</span>
          <span className="cal-next-meta">
            <b>{fmtDay(next.local_date, { weekday: "long", day: "numeric", month: "long" })}</b>
            <span>{next.local_start}–{next.local_end}</span>
            {next.venue_name && <span><MapPin size={14} aria-hidden="true" />{next.venue_name}</span>}
          </span>
        </Link>
        <div className="cal-rsvp" role="group" aria-label={t.yourResponse}>
          {next.open_access ? (
            <button type="button" className="is-interested" disabled={answerBusy}
              aria-pressed={next.my_interest === "interested"} onClick={() => toggleJoin(next)}>
              {next.my_interest === "interested" ? t.goingShort : t.joinSession}
            </button>
          ) : next.event.event_type === 'training' && ctx.me.some(c => c.club.id === next.event.club_id && (next.event.audience === 'club' || c.group?.id === next.event.training_group_id)) && (
            <button type="button" className="is-declined" disabled={answerBusy} aria-pressed={next.my_absence_reported} onClick={() => answer(next)}>
              {next.my_absence_reported ? t.cancelAbsence : t.reportAbsence}
            </button>
          )}
        </div>
      </div>
    );
  })();

  const monthCells = (() => {
    const pad = (utc(`${month}-01`).getUTCDay() + 6) % 7;
    const count = new Date(Date.UTC(Number(month.slice(0, 4)), Number(month.slice(5)), 0)).getUTCDate();
    const cells: React.ReactNode[] = Array.from({ length: pad }, (_, i) => <span key={`pad${i}`} aria-hidden="true" />);
    for (let i = 1; i <= count; i++) {
      const day = `${month}-${String(i).padStart(2, "0")}`;
      const { list, media } = dayContent(day);
      const clips = media.reduce((total, m) => total + m.clips, 0);
      const recordings = media.reduce((total, m) => total + m.recordings, 0);
      const counts = [clips && t.clips(clips), recordings && t.dayVideos(recordings)].filter(Boolean).join(", ");
      const span = list.find((o) => spanDays(o) > 1);
      const dots = list.filter(o => spanDays(o) === 1).slice(0, media.length ? 1 : 3);
      const label = fmtDay(day, { weekday: "long", day: "numeric", month: "long" });
      cells.push(
        <button key={day} type="button" data-cal-day={day} tabIndex={day === date ? 0 : -1} onClick={() => {
          if (day === date) scrollToDay();
          revealDay.current = day !== date;
          update({ date: day });
        }}
          onKeyDown={(event) => {
            const delta = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : event.key === "ArrowDown" ? 7 : event.key === "ArrowUp" ? -7 : 0;
            if (!delta) return;
            event.preventDefault();
            const target = addDays(day, delta);
            pendingFocusDayRef.current = target;
            update({ date: target });
            const immediate = document.querySelector<HTMLButtonElement>(`button[data-cal-day="${target}"]`);
            if (immediate) {
              immediate.focus();
              pendingFocusDayRef.current = null;
            }
          }}
          className={`cal-cell${day < today ? " is-past" : ""}${day === today ? " is-today" : ""}${day === date ? " is-selected" : ""}`}
          aria-pressed={day === date} aria-current={day === today ? "date" : undefined}
          aria-label={`${label}${counts ? " · " + counts : ""}${list.length ? ` · ${list.map((o) => `${t[sourceOf(o)]}: ${o.event.title}`).join(", ")}` : ""}`}>
          <span className="cal-cell-n">{i}</span>
          <span className="cal-cell-dots">{media.length > 0 && <MediaIcon clips={clips > 0} recordings={recordings > 0} />}{dots.map((o) => <i key={o.id} className={`cal-dot cal-src-${sourceOf(o)}${o.open_access && o.my_interest !== "interested" ? " is-open" : ""}`} />)}</span>
          {span && <span className={`cal-cell-span cal-src-${sourceOf(span)}${day === span.local_date ? " is-start" : ""}${day === lastDay(span) ? " is-end" : ""}`} />}
        </button>,
      );
    }
    return cells;
  })();
  const weekdays = Array.from({ length: 7 }, (_, i) => fmtDay(`2026-01-${String(5 + i).padStart(2, "0")}`, { weekday: "short" }).replace(".", ""));
  const monthPanel = (
    <div className="cal-month-wrap">
      {monthMedia?.failed && !recentMedia?.failed && mediaError}
      <div className="cal-month-bar">
        <details className="cal-jump">
          <summary title={t.jumpDate}>
            <span className="cal-month-name">{fmtDay(`${month}-01`, { month: "long" })}</span> <span className="cal-month-year">{month.slice(0, 4)}</span>
            <ChevronDown size={16} aria-hidden="true" />
          </summary>
          <div className="cal-jump-pop">
            <input type="date" aria-label={t.date} value={date} onChange={(e) => validDate(e.target.value) && update({ date: e.target.value })} />
            <button type="button" className="ca-pill" onClick={() => update({ date: today })}>{t.today}</button>
          </div>
        </details>
        <span className="cal-head-fill" />
        <div className="cal-nav2">
          <button type="button" onClick={() => changeMonth(-1)} aria-label={t.previous}><ChevronLeft size={18} /></button>
          <button type="button" onClick={() => changeMonth(1)} aria-label={t.next}><ChevronRight size={18} /></button>
        </div>
      </div>
      <div className="ca-panel cal-month">
        <div className="cal-weekdays" aria-hidden="true">{weekdays.map((d) => <span key={d}>{d}</span>)}</div>
        {Array.isArray(monthData)
          ? <div key={month} className={`cal-grid cal-grid-${monthDirection ?? "initial"}`}>{monthCells}</div>
          : monthData ? <p role="alert" className="cal-empty">{monthData === "incomplete" ? t.incompleteMonth : t.failed}</p>
          : <div className="cal-grid-skeleton" />}
      </div>
    </div>
  );
  const daySheet = (
    <section ref={daySheetRef} className="cal-sheet" aria-label={fmtDay(date, { weekday: "long", day: "numeric", month: "long" })}>
      <h2 className="cal-sheet-h">{date === today ? t.today : fmtDay(date, { weekday: "long", day: "numeric", month: "long" })}</h2>
      <div className="cal-day-events">
        {selected.list.map(o => <EventRow key={o.id} o={o} today={today} search={search}
          media={mediaFor(o, date)} />)}
        <DayMedia items={selected.extra} hasEvents={selected.list.length > 0} />
        {monthMedia && !monthMedia.failed && !selected.extra.length && Array.isArray(monthData) && !selected.list.length && <p className="cal-none">{outsideOnly ? t.noOutside : mediaOnly ? t.noMedia : date === today ? t.nothingToday : t.nothingThatDay}</p>}
      </div>
    </section>
  );

  const unassigned = (me ?? []).filter((c) => c.group === null && c.membership.role === "member");
  return (
    <section className="ca calendar-page cal-main">
      {head(<h1>{t.title}</h1>)}
      <div className="cal-tools">
        <Segmented label={t.title} value={view} onChange={(v) => update({ view: v === "month" ? "month" : null, media: null })}
          options={[["upcoming", t.upcoming], ["month", t.month]] as const} />
        <span className="cal-head-fill" />
        <button type="button" className={`cal-icon${searching || q ? " is-on" : ""}`} aria-label={t.searchToggle} aria-expanded={searching || !!q}
          onClick={() => { if (searching || q) { setSearching(false); update({ q: null }); } else setSearching(true); }}>
          {searching || q ? <X size={18} /> : <Search size={18} />}
        </button>
        <Link className="cal-icon cal-create" to={`/calendar/new${search}`} aria-label={t.create}><Plus size={20} strokeWidth={2.5} /></Link>
      </div>
      {(searching || q) && (
        <label className="cal-search">
          <Search size={17} aria-hidden="true" />
          <input type="search" autoFocus placeholder={t.search} value={q} onChange={(e) => update({ q: e.target.value || null })} />
        </label>
      )}
      <div className="ca-scroll cal-filters" role="group" aria-label={t.source}>
        <select className="cal-type-picker" aria-label={t.source} value={source} onChange={e => update({ source:e.target.value || null })}>
          {(["", "club", "outing", "competition"] as const).map(s => <option key={s} value={s}>{s ? t[s] : t.allShort}</option>)}
        </select>
        {(["", "club", "outing", "competition"] as const).map((s) => (
          <button key={s} type="button" className={`ca-pill cal-type-pill${s ? ` cal-src-${s}` : ""}`} aria-pressed={source === s} onClick={() => update({ source: s || null })}>
            {s && <i className="cal-dot" />}{s ? t[s] : t.allShort}
          </button>
        ))}
        <button type="button" className="ca-pill" aria-pressed={mediaOnly}
          onClick={() => update({ view: "month", media: mediaOnly ? null : "1" })}>
          <MediaIcon />{t.media}
        </button>
        {mediaOnly && !filtered && <button type="button" className="ca-pill cal-outside" aria-pressed={outsideOnly}
          onClick={() => update({ media: outsideOnly ? "1" : "outside" })}>
          {t.outside}
        </button>}
        {(me ?? []).length > 0 && <span className="ca-divider" aria-hidden="true" />}
        {(me ?? []).map((c) => (
          <Link key={c.club.id} className="ca-pill cal-club" to={`/calendar/club/${c.club.id}${search}`} aria-label={`${t.clubPage} ${c.club.short_name || c.club.name}`}>
            <Users size={15} aria-hidden="true" />{c.club.short_name || c.club.name}
          </Link>
        ))}
      </div>
      {recentMedia?.failed && mediaError}
      {unassigned.map((c) => <p key={c.club.id} role="status" className="cal-notice">{t.noGroup(c.club.short_name || c.club.name)}</p>)}
      {answerError && <p role="alert" className="cal-notice is-bad">{t.retrySave}</p>}

      {!ready && !(failed === "failed" || failed === "incomplete") && <PageLoading message={t.loading} />}
      {ready || failed === "failed" || failed === "incomplete" ? (
        view === "month" ? (
          <div className="cal-cols">
            {monthPanel}
            {daySheet}
          </div>
        ) : (
          <div className="cal-cols">
            <div className="cal-stack">
              {failed === "failed" || failed === "incomplete"
                ? <p role="alert" className="cal-notice is-bad">{t.failed} <button type="button" className="ca-pill" onClick={refresh}>{t.retry}</button></p>
                : <>
                  {!filtered && nextCard}
                  <button type="button" className="ca-pill cal-past-toggle" aria-expanded={showPast} onClick={() => update({ past: showPast ? null : "1" })}>
                    {showPast ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronUp size={15} aria-hidden="true" />}{showPast ? t.hidePast : t.pastSessions}
                  </button>
                  {showPast && <div className="cal-agenda is-past">{Array.isArray(pastData) ? agenda(past, pastExtras) : <div className="cal-grid-skeleton" />}</div>}
                  <div className="cal-agenda">{agenda(upcoming, todayExtras)}</div>
                  {/* The notices state the window each claim is honest about
                      (profil 11 C5): a real array for the past emptiness, an
                      error state for failed/incomplete past loads. */}
                  {!showPast && !upcoming.length && !todayExtras.length && <p className="cal-empty">{filtered ? t.emptyFiltered : t.nothingUpcoming}</p>}
                  {showPast && pastData === 'failed' && <p role="alert" className="cal-empty">{t.failed} <button type="button" className="ca-pill" onClick={refresh}>{t.retry}</button></p>}
                  {showPast && pastData === 'incomplete' && <p role="alert" className="cal-empty">{t.incompletePast}</p>}
                  {showPast && Array.isArray(pastData) && recentMedia && !recentMedia.failed && !past.length && !pastExtras.length && <p className="cal-empty">{filtered ? t.emptyFiltered : t.nothingPast}</p>}
                </>}
            </div>
            <aside className="cal-side">
              {monthPanel}
              {daySheet}
            </aside>
          </div>
        )
      ) : null}
    </section>
  );
}
