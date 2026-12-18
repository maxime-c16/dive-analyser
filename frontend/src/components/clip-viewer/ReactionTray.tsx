import { useMemo, useRef, useState, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import { ArrowUp, X } from "lucide-react";
import { REACTION_GROUPS, quickReactions, type ReactionKind } from "./reactionCatalog";
import type { Social } from "./useDiveSocial";
import MemberAvatar from "../MemberAvatar";
import { useModalOverlay } from "../../utils/overlays";

export const WORD_MAX = 120;

/**
 * The quick reaction overlay (like an Instagram story reply): the video dims
 * behind eight big reactions that fit this plongeon, the rest of the set by
 * group, and a free word at the bottom (posted as a comment). A pick sends
 * and closes; a tap on the dimmed video closes.
 */
export default function ReactionTray({ social, performance, moment, busy, me, onReact, onSay, onClose, returnFocus }: {
  social: Social | null;
  performance?: string | null;
  /** The clip's moment kind: a first puts its own reactions first. */
  moment?: string | null;
  /** The viewer, shown beside the word field like a story reply. */
  me?: Parameters<typeof MemberAvatar>[0]["member"];
  busy: boolean;
  onReact: (kind: ReactionKind) => void;
  onSay: (body: string) => Promise<boolean>;
  onClose: () => void;
  /** The opener (Safari never focuses a tapped button). */
  returnFocus?: () => HTMLElement | null;
}) {
  const { t } = useTranslation();
  const quick = useMemo(() => quickReactions(performance, undefined, moment), [performance, moment]);
  const [group, setGroup] = useState<string | null>(null);
  const [word, setWord] = useState("");
  const [failed, setFailed] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);
  const reactions = social?.reactions ?? {};
  // A real modal layer above the viewer: focus stays inside, Escape closes,
  // focus returns to the opener.
  useModalOverlay(dialogRef, { layer: 52, onClose, returnFocus });
  const send = async () => {
    setFailed(false);
    if (await onSay(word)) {
      setWord("");
      onClose();
    } else setFailed(true); // The word stays in the field for another try.
  };
  const button = (kind: ReactionKind, emoji: string, label: string, index: number) => (
    <button key={kind} type="button" className="reaction-overlay-item"
      style={{ "--i": index } as CSSProperties}
      aria-pressed={Boolean(reactions[kind]?.mine)} disabled={busy} onClick={() => onReact(kind)}>
      <span aria-hidden="true">{emoji}</span>
      {label}
    </button>
  );
  const current = REACTION_GROUPS.find((item) => item.key === group) ?? null;
  return (
    <div ref={dialogRef} tabIndex={-1} className="reaction-overlay" role="dialog" aria-modal="true" aria-label={t("reactions.trayTitle")}>
      <button type="button" tabIndex={-1} className="reaction-overlay-scrim" aria-hidden="true" onClick={onClose} />
      {/* Screen readers without an Escape key need a close control. */}
      <button type="button" className="reels-sheet-close" aria-label={t("reactions.close")} onClick={onClose}><X size={20} /></button>
      <div className="reaction-overlay-body">
        <div className="reaction-overlay-quick">
          {quick.map(({ kind, emoji, label }, index) => button(kind, emoji, label, index))}
        </div>
        <div className="reaction-overlay-groups" role="tablist" aria-label={t("reactions.allReactions")}>
          {REACTION_GROUPS.map((item, index) => (
            <button key={item.key} type="button" role="tab" aria-selected={item.key === group}
              aria-controls={item.key === group ? "reaction-overlay-panel" : undefined}
              tabIndex={item.key === group || (!group && index === 0) ? 0 : -1}
              onKeyDown={(event) => {
                const step = { ArrowRight: 1, ArrowLeft: -1, Home: -index, End: REACTION_GROUPS.length - 1 - index }[event.key];
                if (step === undefined) return;
                event.preventDefault();
                const next = REACTION_GROUPS[(index + step + REACTION_GROUPS.length) % REACTION_GROUPS.length];
                setGroup(next.key);
                const tabs = event.currentTarget.parentElement?.querySelectorAll<HTMLElement>("[role=tab]");
                tabs?.[REACTION_GROUPS.indexOf(next)]?.focus();
              }}
              onClick={() => setGroup((open) => (open === item.key ? null : item.key))}>
              {item.label}
            </button>
          ))}
        </div>
        {current && (
          <div id="reaction-overlay-panel" className="reaction-overlay-grid" role="tabpanel" aria-label={current.label}>
            {current.reactions.map(({ kind, emoji, label }, index) => button(kind, emoji, label, index))}
          </div>
        )}
        {failed && <p className="reaction-overlay-error" role="alert">{t("reactions.wordFailed")}</p>}
        <form className="reaction-overlay-word" onSubmit={(event) => { event.preventDefault(); void send(); }}>
          {me && <MemberAvatar member={me} size={40} />}
          <input value={word} maxLength={WORD_MAX} enterKeyHint="send" onChange={(event) => { setWord(event.target.value); setFailed(false); }}
            placeholder={t("reactions.wordPlaceholder")} aria-label={t("reactions.word")} />
          <button type="submit" disabled={busy || !word.trim()} aria-label={t("reactions.send")}>
            <ArrowUp size={18} />
          </button>
        </form>
      </div>
    </div>
  );
}
