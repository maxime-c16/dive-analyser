import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { format, parseISO } from "date-fns";
import { X } from "lucide-react";
import { appLocale } from "../utils/dateLocale";
import { diveCodeName } from "../i18n/diveNames";
import { attemptScore, type Attempt } from "../utils/attemptPresentation";
import { scoreNumber } from "./evaluation/scoreFormatting";
import DiveThumbnail from "./DiveThumbnail";
import { SessionPoster } from "./session-video/SessionGallery";
import { DateGroupActions } from "./LibraryCards";
import { formatDuration, type SharedTrainingSession } from "../services/sessionVideosApi";
import { useModalOverlay } from "../utils/overlays";
import "./DeckView.css";

/** Library rating colours, shared with the other Library cards. */
const RATING_BADGE: Record<string, string> = {
  P: "bg-emerald-400",
  G: "bg-app-accent",
  M: "bg-amber-300",
  B: "bg-orange-400",
  F: "bg-red-400",
};

type DiverName = { id: number; display_name: string };

/** Cards kept visible in a deck stack (top + two underneath). */
const STACK_CARDS = 3;

/**
 * Tab/view-toggle handoff for the FLIP entry. Dives.tsx captures the
 * on-screen rects of the currently visible attempt cards the moment the
 * user leaves a tab/view (before those cards unmount), and the mounted
 * DeckGrid consumes them when the new content lands: cards whose dive was
 * on screen fly from where it actually was and pile into their deck; dives
 * with no captured card — the newly visible divers — rise coherently from
 * below instead. Module-scoped by design: the capture and the consume never
 * happen in the same commit.
 */
const deckEntryRects: { map: Map<number, DOMRect>; at: number } = { map: new Map(), at: 0 };
const DECK_ENTRY_TTL_MS = 5000;

export function captureDeckEntryRects(root: ParentNode = document): void {
  const map = new Map<number, DOMRect>();
  root.querySelectorAll<HTMLElement>("[data-attempt-id]").forEach((el) => {
    if (!el.getClientRects().length) return; // hidden duplicate render (mobile/desktop tiles)
    const id = Number(el.getAttribute("data-attempt-id"));
    if (Number.isFinite(id) && !map.has(id)) map.set(id, el.getBoundingClientRect());
  });
  deckEntryRects.map = map;
  deckEntryRects.at = Date.now();
}

/** Consume the handoff if it is fresh; always clears it (single shot). */
function takeDeckEntryRects(): Map<number, DOMRect> | null {
  const { map, at } = deckEntryRects;
  deckEntryRects.map = new Map();
  deckEntryRects.at = 0;
  if (!map.size || Date.now() - at > DECK_ENTRY_TTL_MS) return null;
  return map;
}

/** Test/edge helper: drop a pending handoff without consuming it. */
export function clearDeckEntryRects(): void {
  deckEntryRects.map = new Map();
  deckEntryRects.at = 0;
}

/**
 * prefers-reduced-motion, read once per mount. jsdom has no matchMedia: an
 * absent API means "motion allowed" and the CSS media query still protects
 * real users who set the preference at the OS level.
 */
function usePrefersReducedMotion() {
  const read = () =>
    typeof window !== "undefined" && Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
  const [reduced] = useState(read);
  return reduced;
}

/**
 * Experimental "decks" Library view (Communauté tab): per day, one deck of
 * cards per diver — the day's dives are visually sorted into their owner's
 * stack. Entry choreography: when Dives.tsx hands over captured rects (tab
 * or view toggle), card faces whose dive was on screen FLIP from their real
 * previous position and pile into their deck, while dives with no origin
 * card (the newly visible divers) rise coherently from below the row on the
 * same curve and stagger; with no handoff the cards fly in from the row's
 * shared pile point. Hovering lifts the deck and fans the stack; activating
 * a deck opens a sheet (bottom sheet on mobile, centered panel on desktop)
 * listing that diver's dives for the session with their real thumbnails.
 */
export default function DeckGrid({
  attempts,
  sessions = [],
  divers = [],
  onOpen,
}: {
  attempts: Attempt[];
  sessions?: SharedTrainingSession[];
  divers?: DiverName[];
  onOpen: (attempt: Attempt) => void;
}) {
  const { t } = useTranslation();
  const reducedMotion = usePrefersReducedMotion();
  // One expansion at a time, identified by its day + diver.
  const [expanded, setExpanded] = useState<{ date: string; deckKey: string } | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  // Entry choreography: cards start at their origin ('origin'), transition
  // into the stacks ('settled'), then hand over to snappy hover transitions
  // ('done'). Reduced motion skips straight to 'done'.
  type Phase = "origin" | "settled" | "done";
  const [phase, setPhase] = useState<Phase>(reducedMotion ? "done" : "origin");

  const groups = useMemo(() => {
    type Group = {
      key: string;
      label: string;
      sessions: SharedTrainingSession[];
      decks: Array<{ diver: string; sessionKey: string; name: string; dives: Attempt[] }>;
    };
    const byDate = new Map<string, Group>();
    for (const attempt of attempts) {
      const key = attempt.dive_datetime.slice(0, 10);
      const diver = String(attempt.diver_id ?? attempt.person_name ?? "me");
      let group = byDate.get(key);
      if (!group) {
        group = {
          key,
          label: format(parseISO(attempt.dive_datetime), "EEEE d MMMM yyyy", { locale: appLocale() }),
          sessions: [],
          decks: [],
        };
        byDate.set(key, group);
      }
      // One deck per diver per SESSION: two pool sessions sharing a calendar
      // date are two séances, and their dives must not merge into one stack.
      const deckKey = `${diver}::${attempt.session_id ?? "none"}`;
      let deck = group.decks.find((d) => d.diver === diver && d.sessionKey === deckKey);
      if (!deck) {
        deck = {
          diver,
          sessionKey: deckKey,
          name:
            attempt.person_name ||
            divers.find((d) => d.id === attempt.diver_id)?.display_name ||
            t("dives.myDives"),
          dives: [],
        };
        group.decks.push(deck);
      }
      deck.dives.push(attempt);
    }
    for (const session of sessions) {
      let group = byDate.get(session.date);
      if (!group) {
        group = {
          key: session.date,
          label: format(parseISO(session.date), "EEEE d MMMM yyyy", { locale: appLocale() }),
          sessions: [],
          decks: [],
        };
        byDate.set(session.date, group);
      }
      group.sessions.push(session);
    }
    const list = [...byDate.values()].sort((a, b) => b.key.localeCompare(a.key));
    // Largest stacks first inside a row, then alphabetical: the inventory reads
    // at a glance and the order is stable across reloads.
    for (const group of list) {
      group.decks.sort(
        (a, b) => b.dives.length - a.dives.length || a.name.localeCompare(b.name),
      );
    }
    return list;
  }, [attempts, sessions, divers, t]);

  // Entry choreography, re-run when the mounted CONTENT changes (not on
  // every parent re-render — hence the content signature):
  //  - fresh rect handoff (tab/view toggle): every card face whose dive was
  //    on screen FLIPs from its captured rect into its deck slot; the dives
  //    with no origin card rise coherently from below the row, fading in.
  //  - no handoff (direct load): every card flies from its row's shared pile
  //    point, the original "sorted into decks" entry.
  //  - content changed with no handoff (search, filters): no replay.
  // The delays interleave every deck of the row (deckIndex*60ms) with the
  // under-cards-first stack build (+110ms per depth) and cascade across day
  // groups (+130ms each), all on one 600ms curve.
  const signature = useMemo(() => attempts.map((attempt) => attempt.id).join(","), [attempts]);
  const previousSignature = useRef<string | null>(null);
  useLayoutEffect(() => {
    const previous = previousSignature.current;
    previousSignature.current = signature;
    const isFirstEntry = previous === null;
    const contentChanged = previous !== signature;
    if (reducedMotion) {
      // A pending handoff must never replay later: drop it, render static.
      clearDeckEntryRects();
      setPhase("done");
      return;
    }
    if (!isFirstEntry && !contentChanged) return;
    const root = rootRef.current;
    if (!root) return;
    const originRects = takeDeckEntryRects();
    if (!isFirstEntry && !originRects) return;
    // Measure every card's slot against its origin (one read pass, then
    // writes — no layout thrash). Origins are CSS custom properties, so the
    // settled flip and the hover fan keep running through the same rules.
    const cards = [...root.querySelectorAll<HTMLElement>(".deck-card")];
    const flipped = new Set<HTMLElement>();
    if (originRects) {
      for (const card of cards) {
        const id = Number(card.getAttribute("data-attempt-id"));
        const origin = Number.isFinite(id) ? originRects.get(id) : undefined;
        if (!origin || origin.width <= 0) continue;
        const slot = card.getBoundingClientRect();
        const scale = Math.min(3, Math.max(0.2, origin.width / Math.max(slot.width, 1)));
        card.style.setProperty("--ox", `${Math.round(origin.left + origin.width / 2 - (slot.left + slot.width / 2))}px`);
        card.style.setProperty("--oy", `${Math.round(origin.top + origin.height / 2 - (slot.top + slot.height / 2))}px`);
        card.style.setProperty("--os", scale.toFixed(3));
        card.style.setProperty("--orot", "0deg");
        flipped.add(card);
      }
    }
    if (flipped.size > 0) {
      // Dives that were not on screen have no origin card: rise from below
      // the scroller edge and fade in on the same curve and stagger.
      for (const card of cards) {
        if (flipped.has(card)) continue;
        card.style.setProperty("--ox", "0px");
        card.style.setProperty("--oy", "84px");
        card.style.setProperty("--os", "0.96");
        card.style.setProperty("--orot", "0deg");
        card.style.setProperty("--oo", "0");
      }
    } else {
      // Default entry: the pile point is the middle of each row; per-deck
      // offsets are measured so cards converge from wherever the row sits.
      for (const row of root.querySelectorAll<HTMLElement>(".deck-row")) {
        const rowRect = row.getBoundingClientRect();
        for (const deck of row.querySelectorAll<HTMLElement>("[data-deck]")) {
          const rect = deck.getBoundingClientRect();
          deck.style.setProperty("--fly-x", `${Math.round(rowRect.left + rowRect.width / 2 - (rect.left + rect.width / 2))}px`);
          deck.style.setProperty("--fly-y", `${Math.round(rowRect.top + rowRect.height / 2 - (rect.top + rect.height / 2) - 24)}px`);
        }
      }
      // Stale per-card origins from a previous flip must not win over the
      // pile fallbacks.
      for (const card of cards) {
        for (const name of ["--ox", "--oy", "--os", "--orot", "--oo"]) card.style.removeProperty(name);
      }
    }
    setPhase("origin");
    const frame = requestAnimationFrame(() => setPhase("settled"));
    const finish = window.setTimeout(() => setPhase("done"), 1500);
    return () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(finish);
      // StrictMode replays this effect: the second setup sees an unchanged
      // signature and returns early, so a cancelled first setup must settle
      // instead of leaving the cards piled at their origin.
      setPhase((current) => (current === "origin" ? "done" : current));
    };
    // The content signature (not the attempts identity) gates re-runs; the
    // scatter offsets are idempotent for unrelated re-renders.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, reducedMotion]);

  const openDeck = (group: (typeof groups)[number], deck: (typeof group.decks)[number]) =>
    setExpanded({ date: group.key, deckKey: deck.sessionKey });
  const closeDeck = useCallback(() => setExpanded(null), []);

  const expandedGroup = expanded ? groups.find((g) => g.key === expanded.date) : null;
  const expandedDeck = expandedGroup?.decks.find((d) => d.sessionKey === expanded?.deckKey) ?? null;

  return (
    <div
      ref={rootRef}
      className={`deck-view${reducedMotion ? " deck-view-static" : ""}${phase !== "origin" ? " deck-settled" : ""}${phase === "done" ? " decks-done" : ""}`}
    >
      {groups.map((group, groupIndex) => (
        <section key={group.key} className="mt-7 first:mt-0" aria-label={group.label}>
          <div className="relative mb-2 flex items-baseline gap-3">
            <h2 className="text-sm font-semibold text-app-text first-letter:uppercase">{group.label}</h2>
            <span className="text-xs tabular-nums text-app-muted">
              {group.decks.reduce((sum, deck) => sum + deck.dives.length, 0) + group.sessions.length}
            </span>
            <span className="h-px flex-1 self-center bg-app-border" aria-hidden="true" />
            <DateGroupActions sessions={group.sessions} dives={group.decks.flatMap((deck) => deck.dives)} />
          </div>
          <div className="deck-row">
            {group.sessions.map((session) => (
              <Link
                key={`session-${session.session_id}`}
                to={`/sessions/shared/${session.session_id}`}
                className="deck-session group flex w-20 shrink-0 snap-start flex-col text-left sm:w-24"
                aria-label={t("libraryUX.sessionRowAria", { count: session.video_count })}
              >
                <div className="relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-app transition-colors group-hover:border-app-strong">
                  {session.videos[0] && <SessionPoster video={session.videos[0]} />}
                  <span className="absolute bottom-1.5 left-1.5 rounded-full bg-app-accent px-1.5 text-[10px] font-bold text-black">
                    {t("libraryUX.sessionBadge")}
                  </span>
                </div>
                <span className="mt-1.5 truncate px-0.5 text-xs font-semibold text-app-text">
                  {t("libraryUX.sessionVideos", { count: session.video_count })}
                </span>
                <span className="px-0.5 text-[11px] text-app-muted">{formatDuration(session.total_duration)}</span>
              </Link>
            ))}
            {group.decks.map((deck, deckIndex) => {
              const stack = deck.dives.slice(0, STACK_CARDS);
              const isOpen = expanded?.date === group.key && expanded.deckKey === deck.sessionKey;
              return (
                <button
                  key={deck.sessionKey}
                  type="button"
                  data-deck={deckIndex}
                  aria-haspopup="dialog"
                  aria-expanded={isOpen}
                  aria-label={t("decks.deckAria", { name: deck.name, count: deck.dives.length })}
                  onClick={() => openDeck(group, deck)}
                  className="deck group relative w-24 shrink-0 snap-start text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-app-accent sm:w-28"
                >
                  <div className="deck-stack relative aspect-[9/16] w-full">
                    {stack
                      .slice(1)
                      .map((attempt, index) => (
                        <DeckCard
                          key={attempt.id}
                          attempt={attempt}
                          cardIndex={index + 1}
                          deckIndex={deckIndex}
                          groupIndex={groupIndex}
                          depth={stack.length - (index + 1)}
                          under
                        />
                      ))}
                    {stack[0] && (
                      <DeckCard
                        attempt={stack[0]}
                        cardIndex={0}
                        deckIndex={deckIndex}
                        groupIndex={groupIndex}
                        depth={stack.length - 1}
                        name={deck.name}
                      />
                    )}
                  </div>
                  {deck.dives.length > 1 && (
                    <span className="deck-count absolute right-0.5 top-0.5 z-10 flex h-6 min-w-6 items-center justify-center rounded-full bg-app-accent px-1.5 font-mono text-xs font-bold text-black tabular-nums shadow">
                      {deck.dives.length}
                    </span>
                  )}
                  <span className="mt-2 flex items-center gap-1.5 px-0.5">
                    <span
                      className="deck-initial flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] font-bold text-black"
                      aria-hidden="true"
                    >
                      {deck.name.slice(0, 1).toUpperCase()}
                    </span>
                    <span className="truncate text-sm font-semibold text-app-text" title={deck.name}>
                      {deck.name}
                    </span>
                  </span>
                  <span className="block px-0.5 text-xs leading-relaxed text-app-muted">
                    {t("decks.diveCount", { count: deck.dives.length })}
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      ))}
      {expandedDeck && expandedGroup && (
        <DeckSheet
          date={expandedGroup.label}
          deck={expandedDeck}
          onClose={closeDeck}
          onOpen={(attempt) => {
            closeDeck();
            onOpen(attempt);
          }}
        />
      )}
    </div>
  );
}

/** One card face inside a deck stack: the dive's real thumbnail. */
function DeckCard({
  attempt,
  cardIndex,
  deckIndex,
  groupIndex,
  depth,
  under = false,
  name,
}: {
  attempt: Attempt;
  cardIndex: number;
  deckIndex: number;
  groupIndex: number;
  depth: number;
  under?: boolean;
  name?: string;
}) {
  const { i18n } = useTranslation();
  // One choreographed wave: day groups cascade (+130ms), decks interleave
  // inside a row (+60ms each), under-cards land before the top card (+110ms
  // per depth) so the pile is "built".
  const delay = groupIndex * 130 + deckIndex * 60 + depth * 110;
  const scatter = [[-7, 4], [5, -3], [-3, 6]][cardIndex % 3];
  return (
    <div
      className={`deck-card${under ? " deck-card-under" : " deck-card-top"}`}
      data-attempt-id={attempt.id}
      style={
        {
          "--ci": cardIndex,
          "--rot0": `${scatter[0]}deg`,
          "--dx0": `${scatter[1]}px`,
          "--d": `${delay}ms`,
        } as React.CSSProperties
      }
      aria-hidden={under || undefined}
    >
      <div className="deck-card-media relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-app bg-app-panel">
        <DiveThumbnail dive={attempt} compact />
        {under ? (
          <span className="absolute inset-0 bg-black/45" aria-hidden="true" />
        ) : (
          <>
            <span
              className={`absolute bottom-1.5 left-1.5 rounded-full px-1.5 py-px text-xs font-bold tabular-nums text-black/80 ${RATING_BADGE[attempt.performance] ?? "bg-app-muted"}`}
            >
              {scoreNumber(attemptScore(attempt), i18n.language)}
            </span>
            {name && (
              <span className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/80 to-transparent px-1.5 pb-1 pt-4 text-[11px] font-semibold text-white/95">
                {name}
              </span>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/**
 * Expanded deck: a bottom sheet on mobile, a centered panel from `sm:` up.
 * Closes on Escape, backdrop click and the close button; focus moves to the
 * close button on open and back to the deck on close.
 */
function DeckSheet({
  date,
  deck,
  onClose,
  onOpen,
}: {
  date: string;
  deck: { name: string; dives: Attempt[] };
  onClose: () => void;
  onOpen: (attempt: Attempt) => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language?.startsWith("fr") ? "fr" : "en";
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const sheetRef = useRef<HTMLDivElement | null>(null);
  const backdropRef = useRef<HTMLDivElement | null>(null);
  // One overlay owner for the whole sheet: focus starts on the close button,
  // Tab is trapped inside the panel, the background is made inert, Escape
  // closes and focus returns to the deck that opened the sheet.
  useModalOverlay(sheetRef, {
    onClose,
    extraRef: backdropRef,
    layer: 70,
    initialFocus: () => closeButtonRef.current,
  });

  return (
    <div className="deck-sheet fixed inset-0 z-40 flex items-end justify-center sm:items-center sm:p-6">
      <div ref={backdropRef} className="deck-sheet-backdrop absolute inset-0 bg-black/70" onClick={onClose} aria-hidden="true" />
      <div
        ref={sheetRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={t("decks.sheetAria", { name: deck.name })}
        className="deck-sheet-panel relative w-full max-w-lg border border-app bg-app-panel-elevated shadow-2xl rounded-t-2xl sm:rounded-2xl"
      >
        <div className="flex items-center gap-2 border-b border-app px-4 py-3">
          <span
            className="deck-initial flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-sm font-bold text-black"
            aria-hidden="true"
          >
            {deck.name.slice(0, 1).toUpperCase()}
          </span>
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold text-app-text" title={deck.name}>
              {deck.name}
            </p>
            <p className="truncate text-xs text-app-muted first-letter:uppercase">{date}</p>
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            onClick={onClose}
            aria-label={t("decks.closeAria")}
            className="deck-sheet-close ml-auto inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-app text-app-muted hover:text-app-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-app-accent"
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
        <div className="max-h-[min(60vh,32rem)] overflow-y-auto px-4 py-3">
          <div className="grid grid-cols-3 gap-3">
            {deck.dives.map((attempt) => {
              const name = diveCodeName(attempt.dive_code, lang);
              return (
                <button
                  key={attempt.id}
                  type="button"
                  onClick={() => onOpen(attempt)}
                  data-attempt-id={attempt.id}
                  className="group flex min-w-0 flex-col text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-app-accent"
                  aria-label={t("dives.openAttemptAria", { code: attempt.dive_code, date: "" })}
                >
                  <div className="relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-app transition-colors group-hover:border-app-strong">
                    <DiveThumbnail dive={attempt} compact />
                    <span
                      className={`absolute bottom-1.5 left-1.5 rounded-full px-1.5 py-px text-xs font-bold tabular-nums text-black/80 ${RATING_BADGE[attempt.performance] ?? "bg-app-muted"}`}
                    >
                      {scoreNumber(attemptScore(attempt), i18n.language)}
                    </span>
                  </div>
                  <span className="mt-1 truncate px-0.5 font-mono text-xs font-semibold text-app-text">
                    {attempt.dive_code}
                  </span>
                  {name !== attempt.dive_code && (
                    <span className="truncate px-0.5 text-[11px] text-app-muted">{name}</span>
                  )}
                </button>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}
