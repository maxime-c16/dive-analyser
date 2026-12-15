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
