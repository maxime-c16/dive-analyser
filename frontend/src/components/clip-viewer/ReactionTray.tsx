import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import { ArrowUp } from "lucide-react";
import { REACTION_GROUPS, quickReactions, type ReactionKind } from "./reactionCatalog";
import type { Social } from "./useDiveSocial";
import MemberAvatar from "../MemberAvatar";

export const WORD_MAX = 120;

/**
 * The quick reaction overlay (like an Instagram story reply): the video dims
 * behind eight big reactions that fit this plongeon, the rest of the set by
 * group, and a free word at the bottom (posted as a comment). A pick sends
 * and closes; a tap on the dimmed video closes.
 */
export default function ReactionTray({ social, performance, busy, me, onReact, onSay, onClose }: {
  social: Social | null;
  performance?: string | null;
  /** The viewer, shown beside the word field like a story reply. */
  me?: Parameters<typeof MemberAvatar>[0]["member"];
  busy: boolean;
  onReact: (kind: ReactionKind) => void;
  onSay: (body: string) => Promise<boolean>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const quick = useMemo(() => quickReactions(performance), [performance]);
  const [group, setGroup] = useState<string | null>(null);
  const [word, setWord] = useState("");
  const dialogRef = useRef<HTMLDivElement>(null);
  const reactions = social?.reactions ?? {};
  useEffect(() => {
    dialogRef.current?.focus({ preventScroll: true });
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      onClose();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);
  const send = async () => {
    if (await onSay(word)) {
      setWord("");
      onClose();
    }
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
      <button type="button" tabIndex={-1} className="reaction-overlay-scrim" aria-label={t("reactions.close")} onClick={onClose} />
      <div className="reaction-overlay-body">
        <div className="reaction-overlay-quick">
          {quick.map(({ kind, emoji, label }, index) => button(kind, emoji, label, index))}
        </div>
        <div className="reaction-overlay-groups" role="tablist" aria-label={t("reactions.allReactions")}>
          {REACTION_GROUPS.map((item) => (
            <button key={item.key} type="button" role="tab" aria-selected={item.key === group}
              onClick={() => setGroup((open) => (open === item.key ? null : item.key))}>
              {item.label}
            </button>
          ))}
        </div>
        {current && (
          <div className="reaction-overlay-grid" role="tabpanel" aria-label={current.label}>
            {current.reactions.map(({ kind, emoji, label }, index) => button(kind, emoji, label, index))}
          </div>
        )}
        <form className="reaction-overlay-word" onSubmit={(event) => { event.preventDefault(); void send(); }}>
          {me && <MemberAvatar member={me} size={40} />}
          <input value={word} maxLength={WORD_MAX} enterKeyHint="send" onChange={(event) => setWord(event.target.value)}
            placeholder={t("reactions.wordPlaceholder")} aria-label={t("reactions.word")} />
          <button type="submit" disabled={busy || !word.trim()} aria-label={t("reactions.send")}>
            <ArrowUp size={18} />
          </button>
        </form>
      </div>
    </div>
  );
}
