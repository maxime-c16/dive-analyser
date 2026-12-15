import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import MemberAvatar from "../MemberAvatar";
import { REACTION_BY_KIND } from "./reactionCatalog";
import type { RecentItem } from "./useDiveSocial";

export const TICKER_INTERVAL_MS = 3000;

/**
 * The bandeau over the caption: who reacted last (photo, name, reaction or
 * word), the others as small photos. Several items take turns. A tap opens
 * the matching tab (reactions or comments).
 */
export default function ReactionTicker({ recent, meId, onOpen }: {
  recent: RecentItem[] | undefined;
  meId?: number | null;
  onOpen: (item: RecentItem) => void;
}) {
  const { t } = useTranslation();
  const items = (recent ?? []).filter((item) => item.type === "comment" || REACTION_BY_KIND[item.kind]);
  const [turn, setTurn] = useState(0);
  const signature = items.map((item) => `${item.type}:${item.user_id}:${item.at}`).join("|");
  useEffect(() => {
    setTurn(0);
    if (items.length < 2) return;
    const timer = setInterval(() => setTurn((value) => value + 1), TICKER_INTERVAL_MS);
    return () => clearInterval(timer);
    // Restart only when the list itself changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature]);
  if (!items.length) return null;
  const item = items[turn % items.length];
  const name = meId != null && item.user_id === meId ? t("reactions.you") : item.name;
  const who = (entry: RecentItem) => entry.user_id ?? `guest:${entry.name}`;
  const others = items.filter((other) => who(other) !== who(item))
    .filter((other, index, list) => list.findIndex((entry) => who(entry) === who(other)) === index)
    .slice(0, 3);
  const reaction = item.type === "reaction" ? REACTION_BY_KIND[item.kind] : null;
  return (
    <button type="button" className="reaction-ticker" onClick={() => onOpen(item)}>
      <span key={`${turn}-${item.at}`} className="reaction-ticker-item" aria-live="off">
        <MemberAvatar member={{ display_name: item.name, avatar_url: item.avatar_url, avatar_hud: item.avatar_hud }} size={24} />
        <b>{name}</b>
        <span className="reaction-ticker-what">
          {reaction ? `${reaction.emoji} ${reaction.label}` : `« ${item.type === "comment" ? item.body : ""} »`}
        </span>
      </span>
      {others.length > 0 && (
        <span className="reaction-ticker-others" aria-hidden="true">
          {others.map((other) => (
            <MemberAvatar key={who(other)} member={{ display_name: other.name, avatar_url: other.avatar_url, avatar_hud: other.avatar_hud }} size={18} />
          ))}
        </span>
      )}
    </button>
  );
}
