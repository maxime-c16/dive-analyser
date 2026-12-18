import catalog from "./reactions.json";

/**
 * The club's own reactions. Mirrors backend/app/assets/reactions.json (a
 * backend test keeps the two identical). Labels are the club's slang, the
 * same in every language. "Bravo" is not here: it is the like.
 */
export type Reaction = { kind: string; emoji: string; label: string };
export type ReactionGroup = { key: string; label: string; reactions: Reaction[] };
export type ReactionKind = string;

export const REACTION_GROUPS: ReactionGroup[] = catalog.groups;
export const REACTIONS: Reaction[] = REACTION_GROUPS.flatMap((group) => group.reactions);
export const REACTION_BY_KIND: Record<string, Reaction> = Object.fromEntries(REACTIONS.map((r) => [r.kind, r]));

export const QUICK_COUNT = 8;
const RECENTS_KEY = "dive-reaction-recents";
const RECENTS_IN_QUICK = 4;

/** What the plongeon most likely deserves, by its rating (P/G good, M middling, B/F a plat). */
const QUICK_BY_RATING: Record<string, ReactionKind[]> = {
  good: ["trou", "propre", "hauteur", "slay", "valide", "poster", "tiktok", "pointes"],
  middle: ["rattrape", "propre", "pointes", "grenouille", "sous_rote", "trop_tot", "montage_cul", "en_4k"],
  bad: ["pont", "plat_parallele", "plat_espace", "beau_bruit", "ca_pique", "boulette", "j_arrete", "caca"],
  any: ["trou", "propre", "hauteur", "slay", "pont", "plat_parallele", "caca", "tiktok"],
};

function ratingGroup(performance: string | null | undefined) {
  if (performance === "P" || performance === "G") return "good";
  if (performance === "M") return "middle";
  if (performance === "B" || performance === "F") return "bad";
  return "any";
}

/** The kinds this device used last, newest first. */
export function recentReactions(): ReactionKind[] {
  try {
    const value = JSON.parse(localStorage.getItem(RECENTS_KEY) ?? "[]");
    return Array.isArray(value) ? value.filter((kind) => kind in REACTION_BY_KIND) : [];
  } catch {
    return [];
  }
}

export function rememberReaction(kind: ReactionKind) {
  try {
    const next = [kind, ...recentReactions().filter((item) => item !== kind)].slice(0, QUICK_COUNT);
    localStorage.setItem(RECENTS_KEY, JSON.stringify(next));
  } catch {
    /* private mode: the quick row just stays the default one */
  }
}

/** The tray's first row: your last few reactions, then the ones that fit this rating. */
/** A first comes with its own reactions (same as the club emails' MOMENT_REACTIONS). */
const QUICK_BY_MOMENT: Record<string, ReactionKind[]> = {
  first_perfect: ["trou", "dix"],
  first_dive: ["unlocked", "hauteur"],
  first_success: ["unlocked", "hauteur"],
  first_height: ["unlocked", "hauteur"],
};

export function quickReactions(performance: string | null | undefined, recents: ReactionKind[] = recentReactions(),
  moment?: string | null): Reaction[] {
  const kinds = [...(moment ? QUICK_BY_MOMENT[moment] ?? [] : []), ...recents.slice(0, RECENTS_IN_QUICK),
    ...QUICK_BY_RATING[ratingGroup(performance)], ...QUICK_BY_RATING.any];
  return [...new Set(kinds)].map((kind) => REACTION_BY_KIND[kind]).filter(Boolean).slice(0, QUICK_COUNT);
}
