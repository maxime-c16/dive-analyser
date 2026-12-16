import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { formatDistanceStrict } from "date-fns";
import { api } from "../../services/api";
import { appLocale } from "../../utils/dateLocale";
import MemberAvatar, { type AvatarHud } from "../MemberAvatar";
import MemberLink from "../activity/MemberLink";
import ReactionChips from "./ReactionChips";
import { REACTION_BY_KIND, type ReactionKind } from "./reactionCatalog";
import type { Social } from "./useDiveSocial";

type Person = {
  user_id: number;
  name: string;
  avatar_url?: string | null;
  avatar_hud?: AvatarHud;
  kinds: ReactionKind[];
  at: string;
};

/** The "Réactions" tab: the totals (tap to add yours), then who reacted with what. */
export default function ReactionPeople({ id, social, own, busy, meId, onReact, chips = true }: {
  id: number;
  social: Social | null;
  own: boolean;
  busy: boolean;
  meId?: number | null;
  onReact: (kind: ReactionKind) => void;
  /** The studio already shows the totals under its actions. */
  chips?: boolean;
}) {
  const { t } = useTranslation();
  const [people, setPeople] = useState<Person[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  // Reload whenever the totals change (your own tap included).
  const signature = JSON.stringify(social?.reactions ?? {});
  const listedFor = useRef(id);
  useEffect(() => {
    let alive = true;
    setFailed(false);
    // Another dive starts empty; the same dive keeps its list while it
    // refreshes (no flicker after your own tap).
    if (listedFor.current !== id) setPeople(null);
    listedFor.current = id;
    api.get<{ people: Person[] }>(`/api/v1/dives/${id}/reactions`)
      .then(({ data }) => { if (alive) setPeople(data.people); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [id, signature, retry]);
  const now = Date.now();
  return (
    <div className="reaction-people">
      {chips && <ReactionChips social={social} own={own} busy={busy} onReact={onReact} />}
      {failed ? (
        <p className="clip-social-error" role="alert">
          {t("clipViewer.reactionsUnavailable")}{" "}
          <button type="button" onClick={() => setRetry((value) => value + 1)}>{t("common.retry")}</button>
        </p>
      ) : people === null ? (
        <p className="reaction-people-empty" role="status">{t("common.loading")}</p>
      ) : !people.length ? (
        <p className="reaction-people-empty">{own ? t("reactions.noneYetOwn") : t("reactions.noneYet")}</p>
      ) : (
        <ul aria-label={t("reactions.who")}>
          {people.map((person) => (
            <li key={person.user_id}>
              <MemberAvatar member={{ display_name: person.name, avatar_url: person.avatar_url, avatar_hud: person.avatar_hud }} size={32} />
              {meId === person.user_id ? <b>{t("reactions.you")}</b>
                : <MemberLink userId={person.user_id} className="reaction-people-name"><b>{person.name}</b></MemberLink>}
              <span className="reaction-people-kinds">
                {person.kinds.map((kind) => REACTION_BY_KIND[kind]).filter(Boolean)
                  .map((reaction) => `${reaction.emoji} ${reaction.label}`).join(" · ")}
              </span>
              {Number.isFinite(Date.parse(person.at)) && <time dateTime={person.at}>
                {formatDistanceStrict(Math.min(now, Date.parse(person.at)), now, { locale: appLocale() })}
              </time>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
