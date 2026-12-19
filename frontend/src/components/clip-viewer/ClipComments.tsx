import { useEffect, useRef, useState } from "react";
import { useTranslation } from 'react-i18next'
import { Send } from "lucide-react";
import { api } from "../../services/api";
import MentionComposer, { keepComposerFocus } from '../mentions/MentionComposer';
import { emptyMentionValue, mentionPayload } from '../mentions/mentionValue';
import CommentThread from "./CommentThread";
import type { Comment } from "./useDiveSocial";
import MemberAvatar from "../MemberAvatar";

export default function ClipComments({
  id,
  onCountChange,
  basePath = `/api/v1/dives/${id}`,
  guestId,
  quickEmojis,
  me,
}: {
  id: number;
  onCountChange: (delta: number) => void;
  basePath?: string;
  /** Reels: one-tap emojis above the composer, added to the comment. */
  quickEmojis?: readonly string[];
  /** Reels: the viewer's avatar beside the field. */
  me?: Parameters<typeof MemberAvatar>[0]["member"];
  guestId?: number;
}) {
  const { t } = useTranslation()
  const [comments, setComments] = useState<Comment[]>([]);
  const [before, setBefore] = useState<number | null>(null);
  const [body, setBody] = useState(emptyMentionValue);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  // Reels: a reply is written in the bottom field, one thread at a time.
  const [replyDock, setReplyDock] = useState<HTMLDivElement | null>(null);
  const [replyingId, setReplyingId] = useState<number | null>(null);
  const mounted = useRef(true);
  const activeId = useRef(id);
  activeId.current = id;
  const latestLoad = useRef(0);
  // Changes made after a read starts must win over that read's snapshot.
  const pendingMutations = useRef(new Map<number, Comment | null>());
  const load = async (cursor?: number) => {
    const request = ++latestLoad.current;
    pendingMutations.current.clear();
    setLoading(true);
    setError("");
    try {
      const { data } = await api.get<{
        items: Comment[];
        next_before: number | null;
      }>(`${basePath}/comments`, {
        params: cursor ? { before: cursor } : {},
      });
      if (!mounted.current || request !== latestLoad.current) return;
      const mutations = new Map(pendingMutations.current);
      setComments((previous) => {
        const rows = new Map(
          (cursor ? [...previous, ...data.items] : data.items).map((item) => [
            item.id,
            item,
          ]),
        );
        for (const [commentId, comment] of mutations) {
          if (comment) rows.set(commentId, comment);
          else rows.delete(commentId);
        }
        return [...rows.values()].sort((a, b) => b.id - a.id);
      });
      setBefore(data.next_before);
    } catch {
      if (mounted.current && request === latestLoad.current)
        setError(t('comments.errorLoad'));
    } finally {
      if (mounted.current && request === latestLoad.current) setLoading(false);
    }
  };
  useEffect(() => {
    mounted.current = true;
    void load();
    return () => {
      mounted.current = false;
      latestLoad.current += 1;
    };
  }, [id, basePath]);
  return (
    <div className="clip-comments">
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          if (!body.body.trim() || busy) return;
          setBusy(true);
          setError("");
          try {
            const { data } = await api.post<Comment>(
              `${basePath}/comments`,
              mentionPayload(body),
            );
            if (!mounted.current || activeId.current !== id) return;
            pendingMutations.current.set(data.id, data);
            setComments((previous) => [
              data,
              ...previous.filter((item) => item.id !== data.id),
            ]);
            setBody(emptyMentionValue());
            onCountChange(1);
          } catch {
            if (mounted.current)
              setError(t('comments.errorPost'));
          } finally {
            if (mounted.current) setBusy(false);
          }
        }}
      >
        <label htmlFor="clip-comment">{t('comments.join')}</label>
        {quickEmojis && (
          <div className="clip-comment-emojis">
            {quickEmojis.map((emoji) => (
              <button key={emoji} type="button" aria-label={t('comments.addEmoji', { emoji })} disabled={busy}
                onClick={() => setBody((value) => ({ ...value, body: value.body + emoji }))}>
                {emoji}
              </button>
            ))}
          </div>
        )}
        <div className="clip-composer-row">
        {me && <MemberAvatar member={me} size={40} />}
        <div className="clip-composer">
          <MentionComposer id="clip-comment" placeholder={t('comments.placeholder')}
            value={body} onChange={setBody} readOnly={busy} allowMentions={guestId === undefined} />
          <button aria-label={t('comments.post')} onPointerDown={keepComposerFocus} onMouseDown={keepComposerFocus} disabled={busy || !body.body.trim()}>
            <Send size={18} />
          </button>
        </div>
        </div>
      </form>
      {quickEmojis && <div className="clip-reply-dock" ref={setReplyDock} />}
      {error && (
        <p role="alert">
          {error} <button onClick={() => void load()}>{t('common.retry')}</button>
        </p>
      )}
      {loading && <p role="status">{t('comments.loading')}</p>}
      {!loading && !error && !comments.length && (
        <div className="clip-empty-comments">
          <p>{t('comments.noComments')}</p>
          <span>{t('comments.beFirst')}</span>
        </div>
      )}
      {comments.map((comment) => (
        <CommentThread key={comment.id} comment={comment} diveId={id} basePath={basePath} guestId={guestId}
          replyDock={quickEmojis ? replyDock : undefined}
          replying={replyingId === comment.id}
          onReplyingChange={(on) => setReplyingId((current) => (on ? comment.id : current === comment.id ? null : current))}
          onCountChange={onCountChange}
          onChange={updated => {
            pendingMutations.current.set(updated.id, updated);
            setComments(rows => rows.map(row => row.id === updated.id ? updated : row));
          }}
          onDelete={async () => {
            await api.delete(`${basePath}/comments/${comment.id}`);
            if (!mounted.current || activeId.current !== id) return;
            pendingMutations.current.set(comment.id, null);
            setComments(rows => rows.filter(row => row.id !== comment.id));
            onCountChange(-1 - (comment.reply_count ?? 0));
          }}
        />

      ))}
      {before && (
        <button
          disabled={loading}
          className="clip-load-more"
          onClick={() => void load(before)}
        >
          {t('comments.olderComments')}
        </button>
      )}
    </div>
  );
}
