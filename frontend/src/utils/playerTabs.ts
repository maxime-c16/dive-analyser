/**
 * The player's two feeds, Instagram style: "Pour toi" (For You) and
 * "Mes plongeons" (the viewer's own dives, newest first). Each keeps its
 * place when the other is open; the last one used is remembered per device.
 * A clip opened from the library, a profile or a session has no tabs.
 */
import { api } from "../services/api";
import { canGoBackInApp } from "./historyBack";

export type PlayerTab = "forYou" | "mine";
const TAB_KEY = "player-tab";
const MINE_KEY = "player-tab-mine-clip";

function read(key: string) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function write(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* not remembered */ }
}

export const lastPlayerTab = (): PlayerTab => (read(TAB_KEY) === "mine" ? "mine" : "forYou");
export const rememberPlayerTab = (tab: PlayerTab) => write(TAB_KEY, tab);
export const keepMineClip = (id: number) => write(MINE_KEY, String(id));

export const MINE_LIBRARY = "/dives?scope=self";
export const mineClipUrl = (id: number) => `${MINE_LIBRARY}&clip=${id}`;
export const MINE_STATE = { playerTabs: true } as const;

/** How long the tab bar slides before the other feed opens, so the switch reads as one motion. */
export const TAB_SLIDE_MS = 200;
export function tabSlide(): Promise<void> {
  const still = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  return new Promise((resolve) => setTimeout(resolve, still ? 0 : TAB_SLIDE_MS));
}

/** Where "Mes plongeons" resumes: the clip last watched there, else the newest own dive. */
export async function mineClip(): Promise<number | null> {
  const kept = Number(read(MINE_KEY));
  if (Number.isInteger(kept) && kept > 0) return kept;
  try {
    const { data } = await api.get<{ items: { id: number }[] }>("/api/v1/dives/library", {
      params: { diver_scope: "self", limit: 1 },
    });
    return data.items[0]?.id ?? null;
  } catch {
    return null;
  }
}

/**
 * History entries the player's two feeds occupy above the page that opened
 * them: one for the first feed, plus one per tab switch. Carried in the
 * location state as `playerDepth`.
 */
export function playerDepth(state: unknown): number {
  const depth = (state as { playerDepth?: unknown } | null)?.playerDepth;
  return typeof depth === "number" && Number.isSafeInteger(depth) && depth > 0 ? depth : 1;
}

/**
 * How far back closing the player goes to reach the page that opened it, or
 * null when that page is not in this tab's history (deep link, tab-bar restore).
 */
export function playerExitSteps(state: unknown): number | null {
  if ((state as { playerNoOrigin?: unknown } | null)?.playerNoOrigin === true || !canGoBackInApp(state)) return null;
  const depth = playerDepth(state);
  const index: unknown = window.history.state?.idx;
  return typeof index === "number" && index >= depth ? depth : null;
}

/**
 * Location state for the other feed: keeps the player's return address and
 * one more entry of depth. A feed with no reachable opener (restored by the
 * mobile tab bar) passes that on, so closing the other feed never steps back
 * into the previous tab.
 */
export function switchedFeedState(state: unknown) {
  const from = (state as { from?: string } | null)?.from;
  const noOrigin = (state as { playerNoOrigin?: unknown } | null)?.playerNoOrigin === true
    || Boolean(state && typeof state === "object" && "mobileTabRestore" in state);
  return { from, playerDepth: playerDepth(state) + 1, ...(noOrigin ? { playerNoOrigin: true } : {}) };
}
