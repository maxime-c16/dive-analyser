import React, { useEffect, useRef, useState } from "react";
import { LogIn, LogOut, ShieldCheck } from "lucide-react";
import { runSessionMutation } from "../contexts/sessionMutex";

/**
 * Authenticated media player (bounded feature surface).
 *
 * Single playback source (GET /api/v1/media/revisions/{id}/play): the backend
 * chooses B2 (short-TTL presigned redirect) or an authenticated legacy
 * source transparently. The <video> element uses NO crossorigin
 * attribute and no fetch(): the redirect is followed by the element itself
 * and Range/seek requests go straight to the provider URL.
 */

interface CanaryRevision {
  media_revision_id: number;
  video_uuid: string;
  storage_location_id: number;
}

function LoginPage({ onLogin }: { onLogin: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      // Standalone canary login: same no-overlap rule as the main login form,
      // so a logout response cannot clear this fresh cookie afterwards.
      const response = await runSessionMutation(() => fetch("/api/v1/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      }));
      if (!response.ok) {
        setError("Login failed");
        return;
      }
      setPassword("");
      onLogin();
    } catch {
      setError("Login failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      onSubmit={submit}
      className="mx-auto mt-8 max-w-sm border border-app bg-app-panel p-6"
    >
      <div className="mb-4 flex items-center gap-2 text-sm font-semibold">
        <ShieldCheck className="h-4 w-4" /> Sign in
      </div>
      <input
        type="email"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        placeholder="Email"
        autoComplete="username"
        className="mb-3 w-full border border-app bg-app-panel-elevated px-3 py-2 text-sm"
        required
      />
      <input
        type="password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        placeholder="Password"
        autoComplete="current-password"
        className="mb-3 w-full border border-app bg-app-panel-elevated px-3 py-2 text-sm"
        required
      />
      {error && <div className="mb-3 text-sm text-red-400">{error}</div>}
      <button
        type="submit"
        disabled={busy}
        className="touch-target inline-flex items-center gap-2 border border-app-strong bg-app-panel px-4 py-2 text-sm font-medium"
      >
        <LogIn className="h-4 w-4" /> {busy ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}

function P5Canary() {
  const [checked, setChecked] = useState(false);
  const [user, setUser] = useState<{ email: string } | null>(null);
  // Page-at-a-time viewing: only the current API page is retained and
  // rendered, so neither state nor DOM grows with the catalog. Back
  // navigation keeps a fixed window of page-boundary cursors only
  // (small ints, no rows); older history is dropped and the first page
  // stays one click away, so navigation can never dead-end.
  const [revisions, setRevisions] = useState<CanaryRevision[]>([]);
  const [pageAfter, setPageAfter] = useState(0);
  const [nextAfter, setNextAfter] = useState<number | null>(null);
  const [prevTrail, setPrevTrail] = useState<number[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loadedOnce, setLoadedOnce] = useState(false);
  const [loadingPage, setLoadingPage] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Whether any loaded page contained a visible revision. A catalog whose
  // revisions are all unauthorized yields empty pages up to the terminal
  // cursor: the empty state must reflect the whole traversal, not just the
  // current page, while an empty page that follows pages with results stays
  // distinct from "no media at all".
  const [seenAnyRevisions, setSeenAnyRevisions] = useState(false);
  // Generation + abort: a pending page must never overwrite a newer account
  // or page. Every identity change bumps the generation and cancels the
  // in-flight request; page turns cancel the previous one. Stale responses
  // are dropped instead of rendered.
  const generationRef = useRef(0);
  const inflightRef = useRef<AbortController | null>(null);
  const PREV_TRAIL_WINDOW = 20;

  const loadPage = async (after: number) => {
    const generation = generationRef.current;
    inflightRef.current?.abort();
    const controller = new AbortController();
    inflightRef.current = controller;
    setLoadingPage(true);
    try {
      const list = await fetch(
        `/api/v1/media/playback/canary/revisions?after=${after}&limit=100`,
        {
          credentials: "same-origin",
          signal: controller.signal,
        },
      );
      if (generation !== generationRef.current || controller.signal.aborted) return;
      if (!list.ok) {
        setRevisions([]);
        setPageAfter(after);
        setNextAfter(null);
        setHasMore(false);
        setLoadedOnce(true);
        return;
      }
      const data = await list.json();
      if (generation !== generationRef.current || controller.signal.aborted) return;
      const page: CanaryRevision[] = data.revisions ?? [];
      setRevisions(page);
      if (page.length > 0) setSeenAnyRevisions(true);
      setPageAfter(after);
      setNextAfter(data.next_after ?? null);
      setHasMore(data.next_after != null);
      setLoadedOnce(true);
    } catch (err) {
      if (generation !== generationRef.current) return;
      if (err instanceof DOMException && err.name === "AbortError") return;
      setError(String((err as Error).message ?? err));
    } finally {
      if (generation === generationRef.current && inflightRef.current === controller) {
        setLoadingPage(false);
      }
    }
  };

  const goNext = async () => {
    if (nextAfter == null) return;
    setPrevTrail((prev) => [...prev.slice(-(PREV_TRAIL_WINDOW - 1)), pageAfter]);
    await loadPage(nextAfter);
  };

  const goFirst = async () => {
    setPrevTrail([]);
    await loadPage(0);
  };

  const goPrev = async () => {
    if (prevTrail.length === 0) return;
    const after = prevTrail[prevTrail.length - 1];
    setPrevTrail((prev) => prev.slice(0, -1));
    await loadPage(after);
  };

  const refresh = async () => {
    generationRef.current += 1;
    const generation = generationRef.current;
    try {
      const me = await fetch("/api/v1/auth/me", { credentials: "same-origin" });
      if (generation !== generationRef.current) return;
      if (me.ok) {
        const body = await me.json();
        if (generation !== generationRef.current) return;
        setUser({ email: body.email });
        setRevisions([]);
        setPageAfter(0);
        setNextAfter(null);
        setPrevTrail([]);
        setHasMore(false);
        setLoadedOnce(false);
        setSeenAnyRevisions(false);
        await loadPage(0);
      } else {
        setUser(null);
      }
    } catch {
      if (generation === generationRef.current) setUser(null);
    } finally {
      if (generation === generationRef.current) setChecked(true);
    }
  };

  useEffect(() => {
    refresh();
    return () => {
      generationRef.current += 1;
      inflightRef.current?.abort();
    };
  }, []);

  if (!checked) {
    return <div className="text-sm text-app-muted">Loading…</div>;
  }

  if (!user) {
    return <LoginPage onLogin={refresh} />;
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold">Media player</h1>
        <button
          type="button"
          onClick={async () => {
            generationRef.current += 1;
            inflightRef.current?.abort();
            await runSessionMutation(() => fetch("/api/v1/auth/logout", {
              method: "POST",
              credentials: "same-origin",
            }));
            setUser(null);
            setRevisions([]);
            setPageAfter(0);
            setNextAfter(null);
            setPrevTrail([]);
            setHasMore(false);
            setLoadedOnce(false);
            setSeenAnyRevisions(false);
          }}
          className="touch-target inline-flex items-center gap-2 border border-app bg-app-panel px-3 py-2 text-sm"
        >
          <LogOut className="h-4 w-4" /> Sign out ({user.email})
        </button>
      </div>

      {error && <div className="text-sm text-red-400">{error}</div>}

      {loadedOnce && revisions.length === 0 && !hasMore && !seenAnyRevisions ? (
        <div className="border border-app bg-app-panel p-4 text-sm text-app-muted">
          No media.
        </div>
      ) : (
        <div className="grid gap-4">
          {revisions.map((revision) => (
            <div
              key={revision.media_revision_id}
              className="border border-app bg-app-panel p-3"
            >
              <div className="mb-2 text-xs font-medium uppercase tracking-wide text-app-muted">
                revision #{revision.media_revision_id} ·{" "}
                {revision.video_uuid.slice(0, 8)}…
              </div>
              {/* No crossorigin attribute by design (P5 §17): the browser
                  follows the 302 itself; Range/seek goes to the provider. */}
              <video
                controls
                preload="metadata"
                width="480"
                src={`/api/v1/media/revisions/${revision.media_revision_id}/play`}
              />
            </div>
          ))}
          <div className="flex gap-2">
            {revisions.length === 0 && loadedOnce && !loadingPage && (
              <div className="border border-app bg-app-panel px-3 py-2 text-sm text-app-muted">
                No accessible revisions on this page.
              </div>
            )}
            {prevTrail.length > 0 && (
              <button
                type="button"
                disabled={loadingPage}
                onClick={goFirst}
                className="touch-target inline-flex items-center justify-center border border-app px-3 py-2 text-sm text-app-muted hover:text-app-text disabled:opacity-60"
              >
                {loadingPage ? "Loading…" : "First page"}
              </button>
            )}
            {prevTrail.length > 0 && (
              <button
                type="button"
                disabled={loadingPage}
                onClick={goPrev}
                className="touch-target inline-flex items-center justify-center border border-app bg-app-panel px-3 py-2 text-sm"
              >
                {loadingPage ? "Loading…" : "Previous page"}
              </button>
            )}
            {hasMore && nextAfter != null && (
              <button
                type="button"
                disabled={loadingPage}
                onClick={goNext}
                className="touch-target inline-flex items-center justify-center border border-app bg-app-panel px-3 py-2 text-sm"
              >
                {loadingPage ? "Loading…" : "Next page"}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default P5Canary;
