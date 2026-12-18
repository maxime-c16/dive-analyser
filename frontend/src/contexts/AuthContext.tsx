import { clearNavigationSession } from '../navigation/sessionContext'
import { clearLibraryCache } from '../services/libraryCache'
import { resetTriageLocal } from '../services/triageLocal'
import { clearCodeSummaryCache } from '../services/codeSummariesApi'
import { clearCodeCommunityCache } from '../services/codeCommunityApi'
import { clearIntentData } from '../services/intentCache'
import { resetPlaybackWarming } from '../utils/playbackWarming'
import type { AvatarIdentity } from '../components/MemberAvatar'
import React, { createContext, useContext, useEffect, useRef, useState } from 'react'
import { runSessionMutation } from './sessionMutex'
import { clearBootstrapSeed, storeBootstrapSeed } from '../services/bootstrap'

export interface AuthUser extends AvatarIdentity {
  user_id: number
  email: string
  display_name: string
  role: 'owner' | 'friend' | 'diver'
  is_admin?: boolean
  divers: { diver_id: number; access_kind: string }[]
  /** Account creation time (naive server time, ISO). */
  created_at?: string | null
  /** Server-side default-off feature switches. */
  features?: { calendar?: boolean; shared_sessions?: boolean }
}

export function isFriend(user: AuthUser | null): boolean {
  return user?.role === 'friend'
}

interface AuthState {
  user: AuthUser | null
  checking: boolean
  unavailable: boolean
  refresh: (options?: { sessionChanged?: boolean }) => Promise<void>
  signOut: () => Promise<void>
}

const AuthContext = createContext<AuthState>({
  user: null,
  checking: true,
  unavailable: false,
  refresh: async () => {},
  signOut: async () => {},
})

const SESSION_RETRY_DELAYS_MS = [0, 400, 1000, 2500, 6000, 10_000, 10_000]

function waitForRetry(ms: number, signal: AbortSignal) {
  return new Promise<void>(resolve => {
    const done = () => {
      window.clearTimeout(timer)
      signal.removeEventListener('abort', done)
      resolve()
    }
    const timer = window.setTimeout(done, ms)
    signal.addEventListener('abort', done, { once: true })
  })
}

async function readIdentity(url: string, signal: AbortSignal) {
  const request = new AbortController()
  const cancel = () => request.abort()
  signal.addEventListener('abort', cancel, { once: true })
  const timeout = window.setTimeout(cancel, 6000)
  try {
    const res = await fetch(url, { credentials: 'same-origin', signal: request.signal })
    return { res, body: res.ok ? await res.json() : null }
  } finally {
    window.clearTimeout(timeout)
    signal.removeEventListener('abort', cancel)
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null)
  const [checking, setChecking] = useState(true)
  const [unavailable, setUnavailable] = useState(false)
  const userRef = useRef<AuthUser | null>(null)
  userRef.current = user

  const generation = useRef(0)
  const inFlight = useRef<AbortController | null>(null)
  const signingOut = useRef(false)
  const signOutPromise = useRef<Promise<void> | null>(null)

  const clearDerivedReads = () => {
    clearIntentData()
    clearLibraryCache()
    clearCodeSummaryCache()
    clearCodeCommunityCache()
  }

  const refresh = async ({ sessionChanged = false } = {}) => {
    // A login submitted while logout is pending must not read the session
    // before the logout response has been applied: queue this refresh until
    // the logout settles, then verify the new session. Without
    // the wait, Login.tsx would navigate while `user` is still null.
    if (signingOut.current && signOutPromise.current) {
      await signOutPromise.current
      if (signingOut.current) return
    }
    const started = ++generation.current
    inFlight.current?.abort()
    const attempt = new AbortController()
    inFlight.current = attempt
    if (sessionChanged && userRef.current) {
      clearNavigationSession(userRef.current.user_id)
      resetPlaybackWarming()
      resetTriageLocal()
      userRef.current = null
      setUser(null)
    }
    if (!userRef.current) setChecking(true)
    setUnavailable(false)
    clearDerivedReads()
    clearBootstrapSeed()
    try {
      for (const delay of SESSION_RETRY_DELAYS_MS) {
        if (delay) await waitForRetry(delay, attempt.signal)
        if (attempt.signal.aborted) return
        try {
          // Prefer the combined shell read at startup. During recovery only
          // identity is required, so retries use the direct session endpoint.
          let result = !delay && !userRef.current ? await readIdentity('/api/v1/bootstrap', attempt.signal) : null
          if (attempt.signal.aborted) return
          if (result && (result.res.status === 404 || result.res.status >= 500)) result = null
          const bootstrapped = result !== null
          const { res, body } = result ?? await readIdentity('/api/v1/auth/me', attempt.signal)
          if (attempt.signal.aborted) return
          if (res.status === 401 || res.status === 403) {
            clearNavigationSession()
            resetPlaybackWarming()
            resetTriageLocal()
            setUser(null)
            return
          }
          if (!res.ok) continue
          const data = bootstrapped ? body?.me : body
          if (!Number.isInteger(data?.user_id) || data.user_id <= 0 || typeof data.email !== 'string') continue
          if (userRef.current && userRef.current.user_id !== data.user_id) {
            clearNavigationSession(userRef.current.user_id)
            resetPlaybackWarming()
            resetTriageLocal()
          }
          clearDerivedReads()
          if (bootstrapped) storeBootstrapSeed(data.user_id, body)
          setUser({
            user_id: data.user_id,
            email: data.email,
            display_name: data.display_name ?? data.email,
            avatar_url: data.avatar_url ?? null,
            avatar_hud: data.avatar_hud ?? 'reticle',
            is_admin: data.is_admin === true,
            role: data.role === 'friend' ? 'friend' : data.role === 'diver' ? 'diver' : 'owner',
            divers: Array.isArray(data.divers) ? data.divers : [],
            created_at: typeof data.created_at === 'string' ? data.created_at : null,
            features: { calendar: data.features?.calendar === true, shared_sessions: data.features?.shared_sessions === true },
          })
          return
        } catch {
          if (attempt.signal.aborted) return
          // Transport and response parsing failures do not decide identity.
        }
      }
      if (!attempt.signal.aborted) setUnavailable(true)
    } finally {
      if (started === generation.current) {
        inFlight.current = null
        clearDerivedReads()
        setChecking(false)
      }
    }
  }

  const signOut = async () => {
    if (signOutPromise.current) return signOutPromise.current
    signingOut.current = true
    const started = ++generation.current
    inFlight.current?.abort()
    inFlight.current = null
    clearNavigationSession(user?.user_id)
    clearDerivedReads()
    clearBootstrapSeed()
    setUser(null)
    setChecking(false)
    setUnavailable(false)
    // Sign-out begins here: tear warm transfers down before the network
    // round-trip, so a stalled logout cannot keep signed-URL pulls running.
    resetPlaybackWarming()
    resetTriageLocal()
    // Serialize with session-establishing requests (login, registration,
    // ...): the logout response must never land after a newer login response
    // and clear the fresh cookie, nor may a login response land first and be
    // revoked by this logout. Callers route those requests through the same
    // lock, so waiting here is sufficient; no extra /me is issued.
    const done = runSessionMutation(async () => {
      try {
        await fetch('/api/v1/auth/logout', {
          method: 'POST',
          credentials: 'same-origin',
        })
      } catch {
        // Cookie is HttpOnly; a network failure still means dropping local state.
      } finally {
        signingOut.current = false
        // Never wipe a session established after this logout started. With
        // serialized mutations that only happens via a path outside the lock,
        // but the guard keeps a late logout settlement from clearing a newer
        // login's local state.
        if (started === generation.current) {
          clearDerivedReads()
          resetPlaybackWarming()
          resetTriageLocal()
          setUser(null)
        }
      }
    })
    signOutPromise.current = done
    done.then(
      () => { if (signOutPromise.current === done) signOutPromise.current = null },
      () => { if (signOutPromise.current === done) signOutPromise.current = null },
    )
    return done
  }

  useEffect(() => {
    refresh()
    return () => { ++generation.current; inFlight.current?.abort() }
  }, [])

  useEffect(() => {
    if (!unavailable) return
    const recover = () => { if (!inFlight.current) void refresh() }
    window.addEventListener('online', recover)
    window.addEventListener('focus', recover)
    return () => {
      window.removeEventListener('online', recover)
      window.removeEventListener('focus', recover)
    }
  }, [unavailable])

  return (
    <AuthContext.Provider value={{ user, checking, unavailable, refresh, signOut }}>
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth() {
  return useContext(AuthContext)
}
