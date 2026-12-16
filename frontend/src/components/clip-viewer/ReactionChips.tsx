import { useState } from "react";
import { useTranslation } from "react-i18next";
import { REACTION_GROUPS, REACTIONS } from "./reactionCatalog";
import type { ReactionKind, Social } from "./useDiveSocial";

/**
 * The club's reactions. The plongeon shows what it received (tap one to add
 * yours); "Réagir" opens the whole set by group. Divers may react to their
 * own plongeons too.
 */
export default function ReactionChips({ social, busy, onReact }: {
  social: Social | null;
  busy: boolean;
  onReact: (kind: ReactionKind) => void;
}) {
  const { t } = useTranslation();
  const [picking, setPicking] = useState(false);
  const reactions = social?.reactions;
  if (!reactions) return null;
  const received = REACTIONS.filter((reaction) => (reactions[reaction.kind]?.count ?? 0) > 0);
  const pick = (kind: ReactionKind) => {
    setPicking(false);
    onReact(kind);
  };
  return (
    <div className="clip-reactions-wrap">
      <div className="clip-reactions" role="group" aria-label={t("clipViewer.reactions")}>
        {received.map(({ kind, emoji, label }) => {
          const { count, mine } = reactions[kind]!;
          return (
            <button key={kind} type="button" className="clip-reaction" aria-pressed={mine} disabled={busy} onClick={() => onReact(kind)}>
              {emoji} {label} <b>{count}</b>
            </button>
          );
        })}
        <button type="button" className="clip-reaction clip-reaction-add" aria-expanded={picking} onClick={() => setPicking((open) => !open)}>
          {picking ? t("reactions.close") : t("reactions.add")}
        </button>
      </div>
      {picking && (
        <div className="clip-reaction-picker">
          {REACTION_GROUPS.map((group) => (
            <section key={group.key} className="clip-reaction-group" aria-label={group.label}>
              <h3>{group.label}</h3>
              <div className="clip-reaction-grid">
                {group.reactions.map(({ kind, emoji, label }) => (
                  <button key={kind} type="button" className="clip-reaction" aria-pressed={Boolean(reactions[kind]?.mine)}
                    disabled={busy} onClick={() => pick(kind)}>
                    {emoji} {label}
                  </button>
                ))}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
