import { useEffect, useState, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import MemberAvatar from "../MemberAvatar";
import { REACTION_BY_KIND } from "./reactionCatalog";
import type { RecentItem } from "./useDiveSocial";

export const TICKER_INTERVAL_MS = 2800;
/** Faces shown in the stack; the others wait their turn behind it. */
const VISIBLE_FACES = 3;

/**
 * Who reacted, over the caption, the way Reels shows friends' likes: a small
 * stack of faces, the front one badged with its reaction (or a bubble for a
 * word), and one line naming them. With several people the stack turns
 * slowly — the front face slides to the back and the next one comes forward
 * — so the space stays one line however many reacted. It turns once
 * through everyone, then rests on the latest person. A tap opens the
 * matching tab (reactions or comments). Keyboard focus holds the stack still,
 * and the button's name says who is in front, so the destination is known.
 */
export default function ReactionTicker({ recent, meId, onOpen }: {
  recent: RecentItem[] | undefined;
  meId?: number | null;
  onOpen: (item: RecentItem, opener: HTMLElement) => void;
}) {
  const { t } = useTranslation();
  // One entry per person, their latest reaction or word, newest first. The
  // server already keeps one per person; guests (no account) stay apart even
  // under the same name.
  const people: RecentItem[] = [];
  for (const item of recent ?? []) {
    if (item.type === "reaction" && !REACTION_BY_KIND[item.kind]) continue;
    if (!people.some((other) => personKey(other) === personKey(item))) people.push(item);
  }
  const [turn, setTurn] = useState(0);
  const [held, setHeld] = useState(false);
  const signature = people.map((item) => `${item.type}:${item.user_id}:${item.at}`).join("|");
  // A new list starts again from its latest person.
  useEffect(() => setTurn(0), [signature]);
  // One full turn, then rest (moving content stops on its own).
  const done = turn >= people.length;
  useEffect(() => {
    if (people.length < 2 || held || done) return;
    // Reduced motion: the stack holds still on the latest person.
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    const timer = setInterval(() => setTurn((value) => value + 1), TICKER_INTERVAL_MS);
    return () => clearInterval(timer);
    // Restart only when the list itself changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, held, done]);
  if (!people.length) return null;
  const count = people.length;
  const front = turn % count;
  const item = people[front];
  const name = meId != null && item.user_id === meId ? t("reactions.you") : item.name;
  const reaction = item.type === "reaction" ? REACTION_BY_KIND[item.kind] : null;
  const what = reaction ? reaction.label : `« ${item.type === "comment" ? item.body : ""} »`;
  return (
    // Focus stops the turn, so the name read out is the one a tap opens.
    <button type="button" className="reaction-ticker"
      aria-label={t(reaction ? "reactions.tickerReactionAria" : "reactions.tickerWordAria", { name, what, count })}
      onFocus={() => setHeld(true)} onBlur={() => setHeld(false)}
      onClick={(event) => onOpen(item, event.currentTarget)}>
      <span className="reaction-orbit" aria-hidden="true"
        style={{ "--faces": Math.min(count, VISIBLE_FACES) } as CSSProperties}>
        {people.map((person, index) => {
          const slot = (index - front + count) % count;
          return (
            <span key={personKey(person)} className="reaction-orbit-face"
              data-slot={slot < VISIBLE_FACES ? slot : "away"}>
              <MemberAvatar member={{ display_name: person.name, avatar_url: person.avatar_url, avatar_hud: person.avatar_hud }} size={32} />
            </span>
          );
        })}
        <span key={turn} className="reaction-ticker-badge">{reaction ? reaction.emoji : "💬"}</span>
      </span>
      <span key={`line-${turn}`} className="reaction-ticker-line">
        <b>{name}</b>{" "}
        <span className="reaction-ticker-what">
          {what}
        </span>
        {count > 1 ? <>{" "}<span className="reaction-ticker-more">+{count - 1}</span></> : null}
      </span>
    </button>
  );
}

function personKey(item: RecentItem): string {
  if (item.user_id != null) return `member:${item.user_id}`;
  return item.type === "comment" ? `guest-comment:${item.comment_id}` : `guest:${item.name}`;
}
