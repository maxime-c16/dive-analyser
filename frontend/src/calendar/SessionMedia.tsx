import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { calendarApi, type SessionMedia } from "./api";
import { calendarMediaState } from "./model";
import { useCalendarStrings } from "./useStrings";

export function useSessionMedia(start: string, end: string, revision: number, sessionId?: number) {
  const key = sessionId ? `session:${sessionId}` : start + end;
  const [state, set] = useState<{ key: string; items: SessionMedia[]; failed?: boolean }>();
  useEffect(() => {
    if (!start && !sessionId) return;
    const controller = new AbortController();
    calendarApi.media(start, end, controller.signal, sessionId).then(({ items }) => {
      if (!controller.signal.aborted) set({ key, items });
    }).catch(() => {
      if (!controller.signal.aborted) set({ key, items: [], failed: true });
    });
    return () => controller.abort();
  }, [start, end, revision, sessionId]);
  return state?.key === key ? state : undefined;
}

/** A strip of film for clips, a camera for recordings, a play cutout for both. */
export function MediaIcon({ clips = true, recordings = false }: { clips?: boolean; recordings?: boolean }) {
  return <svg className="cal-media-icon" viewBox="0 0 24 18" fill="currentColor" aria-hidden="true">
    {recordings ? <>
      <path d="M18 6.2 22 3.6Q23.5 2.8 23.5 4.6v8.8q0 1.8-1.5 1L18 11.8Z" />
      <path fillRule="evenodd" d={`M4 1.5h9a3.5 3.5 0 0 1 3.5 3.5v8a3.5 3.5 0 0 1-3.5 3.5H4A3.5 3.5 0 0 1 .5 13V5A3.5 3.5 0 0 1 4 1.5Z ${clips ? "M6 5v8l6.5-4Z" : "M6 9a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0"}`} />
    </> : <path fillRule="evenodd" d="M4 1h16a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3H4a3 3 0 0 1-3-3V4a3 3 0 0 1 3-3ZM9 4.6v8.8L16 9ZM3 4h2v2H3Zm0 4h2v2H3Zm0 4h2v2H3ZM19 4h2v2h-2Zm0 4h2v2h-2Zm0 4h2v2h-2Z" />}
  </svg>;
}

export function DayMedia({ items, hasEvents }: { items: SessionMedia[]; hasEvents: boolean }) {
  const { t } = useCalendarStrings();
  if (!items.length) return null;
  return <div className="cal-other-media">
    <h3>{items.every(m => m.standalone) ? t.outside : hasEvents ? t.otherMedia : t.dayMedia}</h3>
    {items.map(m => <MediaLinks key={m.session_id} media={m} dayOnly={m.standalone} />)}
  </div>;
}

export function MediaLinks({ media, dayOnly = false, calendarDay = media.date }: { media: SessionMedia; dayOnly?: boolean; calendarDay?: string }) {
  const { t } = useCalendarStrings();
  const [params] = useSearchParams();
  const state = calendarMediaState(calendarDay, params);
  return <div className="cal-media">
    {media.clips > 0 && <Link state={state} to={`/dives?scope=all&session=${media.session_id}&day=${calendarDay}${dayOnly ? "&dayOnly=1" : ""}`}>
      <MediaIcon />{t.clips(media.clips)}
    </Link>}
    {media.recordings > 0 && <Link state={state} to={`/sessions/shared/${media.session_id}`}>
      <MediaIcon clips={false} recordings />{dayOnly ? t.dayVideos(media.recordings) : t.recordings(media.recordings)}
    </Link>}
  </div>;
}
