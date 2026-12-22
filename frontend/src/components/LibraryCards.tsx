import { scoreNumber } from './evaluation/scoreFormatting'
import { Link } from "react-router-dom";
import { SessionPoster } from "./session-video/SessionGallery";
import { formatDuration, startSessionDownload, type SharedTrainingSession } from "../services/sessionVideosApi";
import { api } from "../services/api";
import { batchDelayMs, clipDownloadUrl, startClipDownload } from "../services/clipDownloads";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { format, parseISO } from "date-fns";
import { diveTime } from '../utils/diveTime';
import { CalendarDays, Check, Download, Share2, X } from "lucide-react";
import { appLocale } from "../utils/dateLocale";
import DiveThumbnail from "./DiveThumbnail";
import { diveCodeName } from "../i18n/diveNames";
import { modifiersFor, ratingShort, ratingText, type Attempt } from "../utils/attemptPresentation";

/** Height, context and modifiers; the springboard/platform word is implied by the height. */
function attemptFacts(attempt: Attempt, language: string, syncLabel: string) {
  return [
    attempt.height,
    attempt.is_sync ? syncLabel : null,
    ...modifiersFor(attempt),
    attempt.official_dd ? `DD ${scoreNumber(attempt.official_dd, language)}` : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** Library rating colours, shared with the code cards. */
export const RATING_BADGE: Record<string, string> = {
  P: "bg-emerald-400",
  G: "bg-app-accent",
  M: "bg-amber-300",
  B: "bg-orange-400",
  F: "bg-red-400",
};

export function groupByDay(attempts: Attempt[]) {
  const byDay = new Map<string, { key: string; label: string; items: Attempt[] }>();
  for (const attempt of attempts) {
    const key = attempt.session_date || attempt.dive_datetime.slice(0, 10);
    const existing = byDay.get(key);
    if (existing) existing.items.push(attempt);
    else
      byDay.set(key, {
        key,
        label: format(parseISO(key), "EEEE d MMMM yyyy", { locale: appLocale() }),
        items: [attempt],
      });
  }
  return Array.from(byDay.values());
}

function LibraryCard({
  attempt,
  name,
  onOpen,
  showDiver,
  thumbnail,
}: {
  attempt: Attempt;
  name: string;
  onOpen: () => void;
  showDiver: boolean;
  thumbnail?: (attempt: Attempt) => React.ReactNode;
}) {
  const { t, i18n } = useTranslation();
  return (
    <button
      type="button"
      onClick={onOpen}
      data-attempt-id={attempt.id}
      className="group flex h-full min-w-0 flex-col text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-app-accent"
      aria-label={[
        t("dives.openAttemptAria", {
          code: attempt.dive_code,
          date: format(diveTime(attempt.dive_datetime), "d MMM yyyy", { locale: appLocale() }),
        }),
        showDiver && attempt.person_name,
      ]
        .filter(Boolean)
        .join(" · ")}
    >
      <div className="library-card-media relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-app transition-colors group-hover:border-app-strong">
        {thumbnail ? thumbnail(attempt) : <DiveThumbnail dive={attempt} compact />}
        <span className={`absolute bottom-1.5 left-1.5 rounded-full px-1.5 py-px text-xs font-bold text-black/80 ${RATING_BADGE[attempt.performance] ?? "bg-app-muted"}`} title={ratingText(attempt)}>
          {ratingShort(attempt.performance)}
        </span>
      </div>
      <span className="mt-1.5 px-0.5 font-mono text-sm font-semibold tracking-tight text-app-text">{attempt.dive_code}</span>
      {showDiver && attempt.person_name && (
        <p className="truncate px-0.5 text-xs text-app-text" title={attempt.person_name}>
          {attempt.person_name}
        </p>
      )}
      {name && <p className="mt-0.5 px-0.5 text-sm leading-snug text-app-muted">{name}</p>}
      <p className="mt-auto px-0.5 pt-1 text-xs leading-relaxed text-app-muted">{attemptFacts(attempt, i18n.language, t("dives.syncBadge"))}</p>
    </button>
  );
}

/**
 * Quick actions sitting on every date separator line: download and share.
 * The download target adapts to the day's content:
 * - a day with a "Séance" bundle downloads the bundle's primary video
 *   (videos[0], the recording the session page itself downloads) via
 *   startSessionDownload — the session page's exact mechanism;
 * - a clips-only day downloads each dive's video one at a time, 1 s apart
 *   (browsers block rapid parallel programmatic downloads — the same
 *   spacing as BatchDownload) via startClipDownload, the clip viewer's
 *   own download flow; dives without a video (no video_uuid) are skipped.
 * When a day holds several bundles, the session actions act on the FIRST
 * one listed — sessions arrive date-descending, so that is the most
 * recent — deliberately, with no menu.
 *
 * Share is only offered when there is a session bundle to share (a session
 * share link exists): clips-only days hide it — the per-dive share handler
 * exists (POST /api/v1/dives/{id}/shares) but picking which dive of a
 * multi-dive day to share is not a one-line honest reuse, so no share there.
 *
 * The separator line runs THROUGH the action zone: the buttons are
 * absolutely positioned over the flex-1 line, each with an opaque
 * page-background horizontal halo so the line is not struck through the
 * glyph but stays visible in the gap between the two buttons, and ends at
 * the group's right content edge.
 *
 * Feedback reuses the app's clipboard pattern: the share glyph flips to a
 * check for 3 s (the share sheet's "copied" auto-clear); any failure flips
 * to an X; downloads show the session page's spinner while preparing.
 */
export function DateGroupActions({ sessions, dives }: { sessions: SharedTrainingSession[]; dives: Attempt[] }) {
  const { t } = useTranslation();
  const [feedback, setFeedback] = useState<'idle' | 'copied' | 'error'>('idle');
  const [preparing, setPreparing] = useState(false);
  const mounted = useRef(true);
  const feedbackTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const downloadController = useRef<AbortController | null>(null);
  const clipGapTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    // StrictMode replays effects in development: restore liveness on setup,
    // or the first cleanup's false would suppress feedback forever after.
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (feedbackTimer.current) clearTimeout(feedbackTimer.current);
      if (clipGapTimer.current) clearTimeout(clipGapTimer.current);
      downloadController.current?.abort();
    };
  }, []);
  const flash = (state: 'copied' | 'error') => {
    if (!mounted.current) return;
    setFeedback(state);
    if (feedbackTimer.current) clearTimeout(feedbackTimer.current);
    // Same 3 s auto-clear as the share sheet's "copied" state.
    feedbackTimer.current = setTimeout(() => { if (mounted.current) setFeedback('idle'); }, 3000);
  };
  const download = async () => {
    if (preparing) return;
    const sessionVideo = sessions[0]?.videos[0];
    if (sessionVideo) {
      const controller = new AbortController();
      downloadController.current = controller;
      setPreparing(true);
      try {
        await startSessionDownload(sessionVideo.id, controller.signal);
      } catch {
        flash('error');
      } finally {
        if (mounted.current) setPreparing(false);
        downloadController.current = null;
      }
      return;
    }
    const clips = dives.filter((dive) => dive.video_uuid);
    if (!clips.length) return;
    setPreparing(true);
    try {
      for (let index = 0; index < clips.length; index++) {
        // Same one-per-second hand-off to the browser as BatchDownload.
        try {
          startClipDownload({ id: clips[index].id, name: `dive-${clips[index].id}.mp4`, url: clipDownloadUrl(clips[index].id) });
        } catch {
          flash('error');
          break;
        }
        if (index < clips.length - 1) {
          // The sleep resolves through the timer ref so unmounting freezes
          // the loop instead of downloading behind a dead component.
          await new Promise<void>((resolve) => {
            clipGapTimer.current = setTimeout(resolve, batchDelayMs(index + 1));
          });
        }
      }
    } finally {
      if (mounted.current) setPreparing(false);
    }
  };
  const sessionVideo = sessions[0]?.videos[0];
  const downloadLabel = sessionVideo
    ? t("libraryUX.dateGroupDownloadSession")
    : t("libraryUX.dateGroupDownloadClips");
  // Share target: the session bundle's link when the viewer MANAGES the
  // bundle (the session shares endpoint is owner-checked), else the most
  // recent manageable clip of the day (the feed sorts the group
  // newest-first). A day of unshareable dives offers no share glyph.
  const manageableSessions = sessions.filter((session) => session.can_manage);
  const shareableDive = manageableSessions.length === 0
    ? [...dives].sort((a, b) => b.dive_datetime.localeCompare(a.dive_datetime)).find((dive) => dive.video_uuid && dive.can_manage)
    : null;
  const shareable = manageableSessions.length > 0 || !!shareableDive;
  const shareLabel = manageableSessions.length > 0
    ? t("libraryUX.dateGroupShare")
    : t("libraryUX.dateGroupShareDive");
  const buttonHalo = "touch-target inline-flex shrink-0 items-center justify-center rounded-lg bg-app px-2 text-app-muted hover:text-app-accent disabled:opacity-50";
  const share = async () => {
    try {
      const { data } = manageableSessions.length > 0
        ? await api.post<{ path: string }>(`/api/v1/shared-sessions/${manageableSessions[0].session_id}/shares`)
        : await api.post<{ path: string }>(`/api/v1/dives/${shareableDive!.id}/shares`);
      await navigator.clipboard.writeText(new URL(data.path, window.location.origin).href);
      flash('copied');
    } catch {
      flash('error');
    }
  };
  return (
    <div className="flex shrink-0 items-center gap-1">
      <button
        type="button"
        className={buttonHalo}
        aria-label={downloadLabel}
        title={downloadLabel}
        disabled={preparing || (!sessionVideo && !dives.some((dive) => dive.video_uuid))}
        onClick={() => void download()}
      >
        {preparing
          ? <span className="page-loading-indicator" aria-hidden="true" />
          : <Download className="h-4 w-4" aria-hidden="true" />}
      </button>
      {shareable && (
        <button
          type="button"
          className={buttonHalo}
          aria-label={shareLabel}
          title={shareLabel}
          onClick={() => void share()}
        >
          {feedback === 'copied'
            ? <Check className="h-4 w-4 text-app-accent" aria-hidden="true" />
            : feedback === 'error'
              ? <X className="h-4 w-4 text-red-300" aria-hidden="true" />
              : <Share2 className="h-4 w-4" aria-hidden="true" />}
        </button>
      )}
      {feedback === 'copied' && <span role="status" className="sr-only">{t("libraryUX.dateGroupLinkCopied")}</span>}
      {feedback === 'error' && <span role="alert" className="sr-only">{t("libraryUX.dateGroupActionError")}</span>}
    </div>
  );
}

/**
 * Library grid: one section per day, portrait cards (the clips are filmed
 * upright, so previews play uncropped) with the score on the thumbnail, the
 * dive code, its full localized name and the facts that differ between attempts.
 * Rows stretch so every card in a row shares the same height.
 */
export function LibraryCardGrid({
  attempts,
  onOpen,
  showDiver = false,
  thumbnail,
  calendar = false,
  sessions = [],
}: {
  calendar?: boolean;
  sessions?: SharedTrainingSession[];
  attempts: Attempt[];
  onOpen: (attempt: Attempt) => void;
  showDiver?: boolean;
  /** Replaces the Library thumbnail, for rows that carry their own media URLs. */
  thumbnail?: (attempt: Attempt) => React.ReactNode;
}) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language?.startsWith("fr") ? "fr" : "en";
  const groups = useMemo(() => {
    const days = groupByDay(attempts);
    for (const session of sessions) if (!days.some(d=>d.key===session.date)) days.push({key:session.date,label:format(parseISO(session.date), "EEEE d MMMM yyyy", {locale:appLocale()}),items:[]});
    return days.sort((a, b) => b.key.localeCompare(a.key));
  }, [attempts, sessions]);
  return (
    <div>
      {groups.map((group) => {
        // The day's "Séance" bundles, in API order (date-descending): the
        // quick actions act on the first — the most recent — never a menu.
        const daySessions = sessions.filter((session) => session.date === group.key);
        return (
          <section key={group.key} className="mt-7 first:mt-0" aria-label={group.label}>
            <div className="mb-2 flex items-center gap-1.5 sm:gap-3">
              <h2 className="text-sm font-semibold text-app-text first-letter:uppercase">{group.label}</h2>
              <span className="text-xs tabular-nums text-app-muted">{group.items.length + daySessions.length}</span>
              <span className="h-px flex-1 self-center bg-app-border" aria-hidden="true" />
              {calendar && <Link className="inline-flex min-h-11 min-w-11 items-center justify-center text-app-accent"
                aria-label={`${t("nav.calendar")} · ${group.label}`} state={{ revealDay: true }} to={`/calendar?view=month&date=${group.key}`}>
                <CalendarDays size={18} aria-hidden />
              </Link>}
              <DateGroupActions sessions={daySessions} dives={group.items} />
            </div>
            <div className="grid grid-cols-2 gap-x-3 gap-y-5 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
              {daySessions.map(session => <Link key={`session-${session.session_id}`} to={`/sessions/shared/${session.session_id}`} className="group flex h-full min-w-0 flex-col text-left" aria-label={t("libraryUX.sessionRowAria", { count: session.video_count })}>
              <div className="relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-app">{session.videos[0] && <SessionPoster video={session.videos[0]}/>}<span className="absolute bottom-1.5 left-1.5 rounded-full bg-app-accent px-2 text-xs font-bold text-black">{t("libraryUX.sessionBadge")}</span>{session.clip_triage && session.clip_triage.pending > 0 && <span className="absolute right-1.5 top-1.5 rounded-full border border-amber-300/50 bg-black/85 px-2 py-0.5 text-[11px] font-bold tabular-nums text-amber-300">{t("clipTriage.cardPending", { count: session.clip_triage.pending })}</span>}</div>
              <span className="mt-1.5 text-sm font-semibold">{t("libraryUX.sessionVideos", { count: session.video_count })}</span><span className="text-xs text-app-muted">{formatDuration(session.total_duration)}</span>
            </Link>)}
            {group.items.map((attempt) => {
              const name = diveCodeName(attempt.dive_code, lang);
              return (
                <LibraryCard
                  key={attempt.id}
                  attempt={attempt}
                  name={name === attempt.dive_code ? "" : name}
                  onOpen={() => onOpen(attempt)}
                  showDiver={showDiver}
                  thumbnail={thumbnail}
                />
              );
            })}
            </div>
          </section>
        );
      })}
    </div>
  );
}
