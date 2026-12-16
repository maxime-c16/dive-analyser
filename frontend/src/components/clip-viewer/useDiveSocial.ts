import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../services/api";
import type { AvatarHud } from '../MemberAvatar'
import { useTranslation } from "react-i18next";
export type Social = {
  liked: boolean;
  like_count: number;
  comment_count: number;
  /** The club's reactions this plongeon has (no zeros); absent on shared-link pages. */
  reactions?: Partial<Record<ReactionKind, { count: number; mine: boolean }>>;
  /** Newest reactions and words, newest first (members only). */
  recent?: RecentItem[];
  /** Your own plongeon: reactions are shown, not added (members only). */
  own?: boolean;
};
type RecentAuthor = {
  user_id: number | null;
  name: string;
  avatar_url?: string | null;
  avatar_hud?: AvatarHud;
  at: string;
};
export type RecentItem =
  | (RecentAuthor & { type: "reaction"; kind: ReactionKind })
  | (RecentAuthor & { type: "comment"; comment_id: number; body: string });
export type { ReactionKind } from "./reactionCatalog";
import type { ReactionKind } from "./reactionCatalog";
export type Comment = {
  id: number;
  body: string;
  mentions?: import('../mentions/mentionValue').Mention[];
  author: string;
  avatar_url?: string | null;
  avatar_hud?: AvatarHud;
  user_id: number | null;
  guest_id?: number | null;
  created_at: string;
  parent_id?: number | null;
  liked?: boolean;
  like_count?: number;
  reply_count?: number;
};

export function useDiveSocial(id: number, basePath = `/api/v1/dives/${id}`, onPositive?: (id: number) => void) {
  const { t } = useTranslation();
  const [social, setSocial] = useState<Social | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const activeId = useRef(id);
  activeId.current = id;
  const pending = useRef(false);
  const [epoch, setEpoch] = useState(0);
  useEffect(() => {
    let alive = true;
    setSocial(null);
    setError("");
    api
      .get<Social>(`${basePath}/social`)
      .then(({ data }) => {
        if (alive) setSocial(data);
      })
      .catch(() => {
        if (alive) setError(t("clipViewer.reactionsUnavailable"));
      });
    return () => {
      alive = false;
    };
  }, [id, basePath, epoch, t]);
  const like = useCallback(
    async (liked: boolean) => {
      if (!social || pending.current || social.liked === liked) return;
      pending.current = true;
      setBusy(true);
      setError("");
      try {
        const { data } = await api.put<Social>(`${basePath}/like`, {
          liked,
        });
        if (activeId.current === id) setSocial(data);
        if (liked && data.liked) onPositive?.(id);
      } catch {
        if (activeId.current === id)
          setError(t("clipViewer.likeFailed"));
      } finally {
        pending.current = false;
        setBusy(false);
      }
    },
    [id, basePath, social, t, onPositive],
  );
  const react = useCallback(
    async (kind: ReactionKind) => {
      if (!social?.reactions || pending.current) return;
      const current = social.reactions[kind] ?? { count: 0, mine: false };
      pending.current = true;
      setBusy(true);
      setError("");
      try {
        const { data } = await api.put<Social>(`${basePath}/reactions/${kind}`, { on: !current.mine });
        if (!current.mine && data.reactions?.[kind]?.mine) onPositive?.(id);
        if (activeId.current === id) setSocial(data);
      } catch {
        if (activeId.current === id) setError(t("clipViewer.likeFailed"));
      } finally {
        pending.current = false;
        setBusy(false);
      }
    },
    [id, basePath, social, t, onPositive],
  );
  // Re-read counts and the who-reacted bandeau after a comment changed.
  // Best effort: the change itself already succeeded.
  const refresh = useCallback(async () => {
    try {
      const { data } = await api.get<Social>(`${basePath}/social`);
      if (activeId.current === id) setSocial(data);
    } catch { /* the next open refreshes */ }
  }, [id, basePath]);
  // A free word ("le soleil 🤩") is a top-level comment; the refreshed
  // social puts it in the bandeau and the comment count. Only the post can
  // fail the word: a failed refresh must not invite a duplicate.
  const say = useCallback(
    async (body: string) => {
      const text = body.trim();
      if (!text || pending.current) return false;
      pending.current = true;
      setBusy(true);
      setError("");
      try {
        await api.post(`${basePath}/comments`, { body: text });
      } catch {
        if (activeId.current === id) setError(t("reactions.wordFailed"));
        pending.current = false;
        setBusy(false);
        return false;
      }
      await refresh();
      pending.current = false;
      setBusy(false);
      return true;
    },
    [id, basePath, t, refresh],
  );
  return {
    social,
    setSocial,
    like,
    react,
    say,
    refresh,
    error,
    busy,
    retry: () => setEpoch((value) => value + 1),
  };
}
