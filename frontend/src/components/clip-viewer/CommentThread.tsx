import { formatDistanceStrict } from "date-fns";
import { appLocale } from "../../utils/dateLocale";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from 'react-i18next'
import { Heart, Send, Trash2, X } from "lucide-react";
import { api } from "../../services/api";
import { useAuth } from "../../contexts/AuthContext";
import { appLanguage } from "../../utils/dateLocale";
import MentionComposer, { keepComposerFocus } from '../mentions/MentionComposer';
import MentionText from '../mentions/MentionText';
import { emptyMentionValue, mentionPayload } from '../mentions/mentionValue';
import MemberLink from "../activity/MemberLink";
import MemberAvatar from '../MemberAvatar'
import type { Comment } from "./useDiveSocial";

export default function CommentThread({ comment, diveId, basePath = `/api/v1/dives/${diveId}`, guestId, onDelete, onCountChange, onChange, onReply, nested = false, replyDock, replying = false, onReplyingChange }: {
  comment: Comment;
  diveId: number;
  basePath?: string;
  guestId?: number;
  onDelete: () => Promise<void>;
  onCountChange: (delta: number) => void;
  onChange: (comment: Comment) => void;
  nested?: boolean;
  onReply?: (comment: Comment) => void;
  /** Reels: replies are written in the sheet's bottom field, under a "Replying to" bar. */
  replyDock?: HTMLElement | null;
  /** With replyDock: whether this thread owns the bottom field. */
  replying?: boolean;
  onReplyingChange?: (replying: boolean) => void;
}) {
  const { t } = useTranslation()
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const setReplying = (on: boolean) => onReplyingChange?.(on);
  const [replies, setReplies] = useState<Comment[]>([]);
  const [before, setBefore] = useState<number | null>(null);
  const [body, setBody] = useState(emptyMentionValue);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);
  const alive = useRef(true);
  const latestComment = useRef(comment);
  latestComment.current = comment;
  const replyMutations = useRef(new Map<number, Comment | null>());
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  const input = useRef<HTMLTextAreaElement>(null);
  // The docked field mounts in a later commit and stays disabled while the
  // replies load: focus it once it can take text.
  useEffect(() => {
    if (replying && replyDock && !busy) input.current?.focus();
  }, [replying, replyDock, busy]);
  const load = async (cursor?: number) => {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    replyMutations.current.clear();
    try {
      const { data } = await api.get<{ items: Comment[]; next_before: number | null }>(`${basePath}/comments`, { params: { parent_id: comment.id, before: cursor } });
      if (!alive.current) return;
      const mutations = new Map(replyMutations.current);
      setReplies(previous => {
        const rows = new Map((cursor ? [...previous, ...data.items] : data.items).map(row => [row.id, row]));
        for (const [replyId, reply] of mutations) {
          if (reply) rows.set(replyId, reply);
          else rows.delete(replyId);
        }
        return [...rows.values()].sort((a, b) => b.id - a.id);
      });
      setBefore(data.next_before);
    } catch { setError(t('comments.errorLoadReplies')); }
    finally { pending.current = false; setBusy(false); }
  };
  const lastTap = useRef(0);
  const setLiked = (liked: boolean) => void mutate(async () => {
    const { data } = await api.put<Comment>(`${basePath}/comments/${comment.id}/like`, { liked });
    if (alive.current) onChange({ ...latestComment.current, liked: data.liked, like_count: data.like_count });
  });
  const mutate = async (action: () => Promise<void>) => {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try { await action(); }
    catch { setError(t('comments.errorSaveReply')); }
    finally { pending.current = false; setBusy(false); }
  };
  const replyForm = (
        <form onSubmit={event => {
          event.preventDefault();
          if (!body.body.trim()) return;
          void mutate(async () => {
            const { data } = await api.post<Comment>(`${basePath}/comments`, { ...mentionPayload(body), parent_id: comment.id });
            if (!alive.current) return;
            replyMutations.current.set(data.id, data);
            setReplies(rows => [data, ...rows]);
            setBody(emptyMentionValue());
            onChange({ ...latestComment.current, reply_count: (latestComment.current.reply_count ?? 0) + 1 });
            onCountChange(1);
            if (replyDock) setReplying(false);
          });
        }}>
          <div className="clip-reply-to">
            <label htmlFor={`reply-${comment.id}`}>{t('comments.replyTo')} {comment.author}</label>
            {replyDock && <button type="button" aria-label={t('comments.cancelReply')} onClick={() => { setReplying(false); setBody(emptyMentionValue()); }}><X size={18} /></button>}
          </div>
          <div className="clip-composer">
            <MentionComposer inputRef={input} id={`reply-${comment.id}`} placeholder={t('comments.replyPlaceholder')}
              value={body} onChange={setBody} readOnly={busy} allowMentions={guestId === undefined} />
            <button type="submit" onPointerDown={keepComposerFocus} onMouseDown={keepComposerFocus} aria-label={t('comments.postReplyTo', { author: comment.author })} disabled={busy || !body.body.trim()}><Send size={18} /></button>
          </div>
        </form>
  );
  return <div className="clip-thread">
    <article className="clip-comment">
      <MemberAvatar member={user && comment.user_id === user.user_id ? { ...user, display_name: user.display_name || comment.author } : { display_name: comment.author, avatar_url: comment.avatar_url, avatar_hud: comment.avatar_hud }} size={36} />
      <div>
        {comment.user_id ? (
          <MemberLink userId={comment.user_id} className="comment-author-link" ariaLabel={t('comments.viewProfileBy', { author: comment.author })}>
            <strong>{comment.author}</strong>
          </MemberLink>
        ) : (
          <strong>{comment.author}</strong>
        )}
        <time dateTime={comment.created_at}>{commentWhen(comment.created_at)}</time>
        {/* Double tap on the words likes the comment, as on Instagram. */}
        <p onPointerUp={(event) => {
          if (event.pointerType === 'mouse') return;
          const now = event.timeStamp;
          if (now - lastTap.current < 320) { lastTap.current = 0; if (!comment.liked) setLiked(true); }
          else lastTap.current = now;
        }}><MentionText body={comment.body} mentions={comment.mentions} /></p>
        <div className="clip-comment-actions">
          <button type="button" aria-label={t('comments.likeBy', { author: comment.author })} aria-pressed={comment.liked ?? false} disabled={busy} onClick={() => setLiked(!comment.liked)}><Heart size={16} fill={comment.liked ? "currentColor" : "none"} />{comment.like_count ? comment.like_count : null}</button>
          <button type="button" disabled={busy} aria-expanded={nested ? undefined : open} onClick={() => {
            if (nested) { onReply?.(comment); return; }
            setOpen(true);
            setReplying(true);
            if (!open) void load();
            requestAnimationFrame(() => input.current?.focus());
          }}>{t('comments.reply')}</button>
        </div>
      </div>
      {(guestId !== undefined ? comment.guest_id === guestId : (comment.user_id === user?.user_id || user?.is_admin)) && <button type="button" aria-label={t('comments.deleteBy', { author: comment.author })} disabled={busy} onClick={() => void mutate(onDelete)}><Trash2 size={16} /></button>}
    </article>
    {error && <p role="alert">{error} {open && <button onClick={() => void load()}>{t('comments.retryReplies')}</button>}</p>}
    {!nested && <>
      {!!comment.reply_count && <button className="clip-thread-toggle" type="button" disabled={busy} aria-expanded={open} onClick={() => { setOpen(!open); if (!open) void load(); }}>{open ? t('comments.hideReplies') : t('comments.viewReplies', { count: comment.reply_count })}</button>}
      {open && <div className="clip-thread-replies">
        {replies.map(reply => <CommentThread key={reply.id} comment={reply} diveId={diveId} basePath={basePath} guestId={guestId} nested onReply={reply => {
          setBody(previous => previous.body ? previous : {
            body: `@${reply.author} `,
            mentions: guestId === undefined && reply.user_id ? [{ user_id: reply.user_id, start: 0, end: reply.author.length + 1 }] : [],
          }); setReplying(true); requestAnimationFrame(() => input.current?.focus());
        }} onCountChange={onCountChange} onChange={updated => {
          replyMutations.current.set(updated.id, updated);
          setReplies(rows => rows.map(row => row.id === updated.id ? updated : row));
        }} onDelete={async () => {
          await api.delete(`${basePath}/comments/${reply.id}`);
          if (!alive.current) return;
          replyMutations.current.set(reply.id, null);
          setReplies(rows => rows.filter(row => row.id !== reply.id));
          onChange({ ...latestComment.current, reply_count: Math.max(0, (latestComment.current.reply_count ?? 0) - 1) });
          onCountChange(-1);
        }} />)}
        {busy && <p role="status">{t('comments.savingReplies')}</p>}
        {before && <button type="button" className="clip-load-more" disabled={busy} onClick={() => void load(before)}>{t('comments.olderReplies')}</button>}
        {!replyDock && replyForm}
      </div>}
      {replyDock && replying && createPortal(replyForm, replyDock)}
    </>}
  </div>;
}

/** "2 heures" for the past week (Instagram's comment time), the date after. */
function commentWhen(iso: string): string {
  const at = Date.parse(iso);
  if (!Number.isFinite(at)) return "";
  const now = Date.now();
  if (now - at < 7 * 24 * 3600 * 1000) return formatDistanceStrict(Math.min(at, now), now, { locale: appLocale() });
  return new Date(at).toLocaleDateString(appLanguage());
}
