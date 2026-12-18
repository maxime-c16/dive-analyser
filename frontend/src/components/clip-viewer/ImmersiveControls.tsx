import { fmtRate } from '../../utils/formatNumber'
import React, { useEffect, useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { createPortal } from "react-dom";
import { Heart, Maximize, Minimize, Pause, Play, Volume2, VolumeX } from "lucide-react";

import { PLAYBACK_RATES } from "./ClipViewerNavigation";
import { reelsSound } from "./reelsSound";
import { useMediaPlaybackState } from "../../hooks/useMediaPlaybackState";

type FullscreenVideo = HTMLVideoElement & { webkitEnterFullscreen?: () => void; webkitExitFullscreen?: () => void; webkitDisplayingFullscreen?: boolean };

const clock = (seconds: number) => {
  const hours = Math.floor(seconds / 3600);
  const minutes = hours ? String(Math.floor(seconds / 60) % 60).padStart(2, '0') : Math.floor(seconds / 60);
  return `${hours ? `${hours}:` : ''}${minutes}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
};

/** One gesture owner keeps taps, double taps, holds and swipes mutually exclusive. */
export interface FeedDragEnd {
  /** Finger displacement in px when the gesture ended (negative = swiped up). */
  dy: number;
  /** Release velocity in px/ms, signed like dy (0 when cancelled). */
  velocity: number;
  cancelled: boolean;
}

const DRAG_ENGAGE_PX = 10;

export default function ImmersiveControls({
  videoRef,
  soundRef,
  playbackRate,
  onPlaybackRateChange,
  durationHint,
  onFullscreenPending,
  onPlayRequested,
  onUserPlayIntent,
  onUserPauseIntent,
  onUserSeek,
  onUserTap,
  onTapAt,
  autoMuted = false,
  mediaPresented = true,
  gestureOnly = false,
  waitCovered = false,
  onLike,
  onNavigate,
  dragEnabled = false,
  onDragUpdate,
  onDragEnd,
  onPinchStart,
  onPinchUpdate,
  onPinchEnd,
  onHudPauseChange,
  onHudPressChange,
  reels = false,
  autoScroll = false,
  sheetMuteSlot = null,
}: {
  videoRef: RefObject<HTMLVideoElement>;
  soundRef?: RefObject<HTMLVideoElement>;
  playbackRate: number;
  /** When set, the transport row offers the playback speed. */
  onPlaybackRateChange?: (rate: number) => void;
  /** Show a known duration before the browser loads metadata. Seeking still waits for the media. */
  durationHint?: number | null;
  onFullscreenPending?: () => void;
  onPlayRequested?: () => void;
  /** A deliberate user play (transport, surface tap, keyboard click). */
  onUserPlayIntent?: () => void;
  /** A deliberate user pause: latches the player against programmatic re-play. */
  onUserPauseIntent?: () => void;
  onUserSeek?: (video: HTMLVideoElement, target: number, source: number) => void;
  /**
   * False until the video has presented its first real frame: the visible
   * play indicator, transport and scrub wait for that moment, while the
   * gesture surface (tap, double-tap like, hold, drag, pinch) stays live so
   * the pager handoff works over the incoming-clip cover.
   */
  mediaPresented?: boolean;
  autoMuted?: boolean;
  /** A surface tap was accepted: it supersedes any pending autoplay attempt
   *  before the double-tap delay decides between play/pause and Like. */
  onUserTap?: () => void;
  /** A single tap at this screen point: true when the owner used it (for
   *  example, it landed on a caption drawn over the clip), so play/pause
   *  stays as it is. Overlays then need not catch touches that start swipes. */
  onTapAt?: (x: number, y: number) => boolean;
  /** No playable video at all: the surface only carries swipes, so assistive
   *  tech skips it (the clip's state card speaks instead). */
  gestureOnly?: boolean;
  /** The owner already shows its own loading layer: no second wait ring. */
  waitCovered?: boolean;
  onLike?: () => void;
  onNavigate?: (direction: -1 | 1) => void;
  /**
   * Feed-pager mode (mobile): a vertically-dominant drag is reported to the
   * parent frame-by-frame so the dive follows the finger, and the parent
   * decides commit vs spring-back on release. When set, the legacy
   * release-threshold swipe navigation is suppressed for consumed drags;
   * taps, double-tap likes and holds are unchanged.
   */
  dragEnabled?: boolean;
  onDragUpdate?: (dy: number) => void;
  onDragEnd?: (result: FeedDragEnd) => void;
  /**
   * Instagram-style pinch, reported live so the parent can make the video
   * follow the fingers: `ratio` is the current finger span over the span when
   * the second finger landed (<1 = closing, >1 = spreading). The parent owns
   * the visuals and decides what the release settles to.
   */
  onPinchStart?: () => void;
  /** `center` is the fingers' midpoint, in client pixels. */
  onPinchUpdate?: (ratio: number, center: { x: number; y: number }) => void;
  onPinchEnd?: (cancelled: boolean) => void;
  /**
   * Auto-hiding HUD: announced on every actual paused-state change (and once
   * on mount with the element's current state). The parent holds the HUD up
   * while `paused` is true and arms its hide timer the moment playback
   * resumes.
   */
  onHudPauseChange?: (paused: boolean) => void;
  /**
   * Auto-hiding HUD: true from the moment the hold gesture engages (sustained
   * press = 2× speed) until release or cancel — press or not, the parent
   * clears the overlays while the finger holds, even on a paused clip, and
   * shows them again on release.
   */
  onHudPressChange?: (pressing: boolean) => void;
  /**
   * Instagram Reels layout (phone clip viewer): no transport row, a thin
   * scrubbable progress line, a mute badge only while muted, and two holds —
   * the edges play at 2×, the middle pauses with the overlays cleared.
   */
  reels?: boolean;
  /** Reels: at the end, go to the next clip instead of looping. */
  autoScroll?: boolean;
  /** Reels: beside the small video while a sheet is open (Instagram). */
  sheetMuteSlot?: HTMLElement | null;
}) {
  const { t } = useTranslation();
  const [muted, setMuted] = useState(false);
  const [progress, setProgress] = useState(0);
  const [duration, setDuration] = useState(0);
  const [nativeFullscreen, setNativeFullscreen] = useState<'unavailable' | 'pending' | 'ready'>('unavailable');
  const [fullscreen, setFullscreen] = useState(false);
  const [holding, setHolding] = useState(false);
  const [heart, setHeart] = useState<{ x: number; y: number; id: number } | null>(null);
  const [holdKind, setHoldKind] = useState<'speed' | 'pause' | null>(null);
  const [scrubbing, setScrubbing] = useState(false);
  const holdResume = useRef(false);
  const scrubResume = useRef(false);
  const displayDuration = duration || durationHint;
  // The icon follows what the element does, not just `paused`: a frozen
  // frame while data arrives shows a ring, never ⏸, and ▶ only appears when
  // a tap will play. A tap during a wait pauses; nothing reloads the source.
  const { state: mediaState, waitVisible } = useMediaPlaybackState(videoRef);
  const mediaStateRef = useRef(mediaState);
  mediaStateRef.current = mediaState;
  const waitCoveredRef = useRef(waitCovered);
  waitCoveredRef.current = waitCovered;
  const failed = mediaState === 'failed';
  const showsPaused = mediaState === 'paused';
  const showWait = waitVisible && mediaPresented && !waitCovered;
  const showPlay = showsPaused && mediaPresented && !waitCovered && !scrubbing;
  // The small button reacts at once to a cold start (nothing to show yet)
  // and while the owner's own loading layer is up; mid-clip waits keep the
  // short reveal delay.
  const transportWait = !failed && (waitCovered || (!showsPaused && (mediaState === 'loading' || waitVisible)));
  const controlsRef = useRef<HTMLButtonElement>(null);
  const holdTimer = useRef<ReturnType<typeof setTimeout>>();
  const tapTimer = useRef<ReturnType<typeof setTimeout>>();
  const heartTimer = useRef<ReturnType<typeof setTimeout>>();
  const gesture = useRef<{
    x: number;
    y: number;
    held: boolean;
    restoringSound: boolean;
    moved: boolean;
    engaged: boolean;
    lastDy: number;
    samples: Array<{ y: number; t: number }>;
  } | null>(null);
  const dragEnabledRef = useRef(dragEnabled);
  dragEnabledRef.current = dragEnabled;
  const dragUpdateRef = useRef(onDragUpdate);
  dragUpdateRef.current = onDragUpdate;
  const dragEndRef = useRef(onDragEnd);
  dragEndRef.current = onDragEnd;
  const rateRef = useRef(playbackRate);
  rateRef.current = playbackRate;
  const reelsRef = useRef(reels);
  reelsRef.current = reels;
  const autoScrollRef = useRef(autoScroll);
  autoScrollRef.current = autoScroll;
  const navigateRef = useRef(onNavigate);
  navigateRef.current = onNavigate;
  const pinchStartRef = useRef(onPinchStart);
  pinchStartRef.current = onPinchStart;
  const pinchUpdateRef = useRef(onPinchUpdate);
  pinchUpdateRef.current = onPinchUpdate;
  const pinchEndRef = useRef(onPinchEnd);
  pinchEndRef.current = onPinchEnd;
  const tapAtRef = useRef(onTapAt);
  tapAtRef.current = onTapAt;
  // HUD signals are deferred the same way, so a remount (source change) never
  // resubscribes the parent's effects to a stale closure.
  const hudPauseRef = useRef(onHudPauseChange);
  hudPauseRef.current = onHudPauseChange;
  const hudPressRef = useRef(onHudPressChange);
  hudPressRef.current = onHudPressChange;
  // Every finger currently on the surface, and the span of an active pinch.
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const pinch = useRef<{ span: number } | null>(null);
  // Mirrors `holding` for the HUD press signal: broadcast only on real
  // transitions, and still releasable from the unmount cleanup below.
  const hudPressed = useRef(false);

  const toggleFullscreen = () => {
    const video = videoRef.current;
    if (!video) return;
    const stage = controlsRef.current?.parentElement;
    if (document.fullscreenElement) {
      void document.exitFullscreen?.().catch(() => {});
    } else if (document.fullscreenEnabled !== false && stage?.requestFullscreen) {
      void stage.requestFullscreen().catch(() => {});
    } else {
      const nativeVideo = video as FullscreenVideo;
      try {
        if (nativeVideo.webkitDisplayingFullscreen) nativeVideo.webkitExitFullscreen?.();
        else if (video.readyState >= HTMLMediaElement.HAVE_METADATA) nativeVideo.webkitEnterFullscreen?.();
        else if (nativeVideo.webkitEnterFullscreen) onFullscreenPending?.();
      } catch { /* A media reset or iOS presentation restriction can still reject the request. */ }
    }
  };
  const scrubStart = useRef<number | null>(null);
  const scrubRelease = useRef<number | null>(null);
  useEffect(() => () => {
    if (scrubRelease.current !== null) cancelAnimationFrame(scrubRelease.current);
  }, []);
  const seek = (video: HTMLVideoElement, target: number, source = video.currentTime) => {
    if (video.currentTime === target) return;
    onUserSeek?.(video, target, source);
    video.currentTime = target;
  };
  const handleKeyboard = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const video = videoRef.current;
    if (!video) return;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      if (!Number.isFinite(video.duration) || video.duration <= 0) return;
      event.preventDefault(); event.stopPropagation();
      const direction = event.key === 'ArrowLeft' ? -1 : 1;
      seek(video, Math.max(0, Math.min(video.duration, video.currentTime + direction * 5)));
    } else if (event.key.toLowerCase() === 'm') {
      event.preventDefault(); event.stopPropagation();
      toggleMute();
    } else if (event.key.toLowerCase() === 'f') {
      event.preventDefault(); event.stopPropagation(); toggleFullscreen();
    }
  };
  // A deliberate mute on Reels holds for the whole session, like Instagram.
  const toggleMute = () => {
    const sound = soundRef?.current || videoRef.current;
    if (!sound) return;
    sound.muted = !sound.muted;
    if (reelsRef.current) reelsSound.muted = sound.muted;
  };
  const toggle = () => {
    const video = videoRef.current;
    if (!video || video.error) return;
    // The owner is reloading the source to resume: nothing to pause or play
    // until the element can play. Once it can, a tap always plays.
    if (video.readyState < HTMLMediaElement.HAVE_FUTURE_DATA
      && (waitCoveredRef.current || (video.paused && mediaStateRef.current !== 'paused'))) return;
    if (video.paused) {
      onUserPlayIntent?.();
      onPlayRequested?.();
      void video.play().catch(() => { /* The element stays paused; the state follows it. */ });
    } else {
      onUserPauseIntent?.();
      video.pause();
    }
  };
  // Instagram: the clip holds still while the finger scrubs, then plays on.
  // The finger's x on the whole bar sets the time: iOS Safari would only move
  // a range by its (invisible, 2px) thumb.
  const seekTo = (event: React.PointerEvent<HTMLInputElement>) => {
    const video = videoRef.current;
    const length = video?.duration;
    if (!video || !length || !Number.isFinite(length)) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (!rect.width) return;
    const at = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)) * length;
    seek(video, at, scrubStart.current ?? video.currentTime);
    setProgress(at);
  };
  const startScrub = (event: React.PointerEvent<HTMLInputElement>) => {
    if (event.button !== 0 || !event.isPrimary) return;
    // The full-width custom scrub already sets the time. Suppress the
    // native pointer input, which would issue a second, rounded seek.
    event.preventDefault();
    event.currentTarget.focus({ preventScroll: true });
    try { event.currentTarget.setPointerCapture(event.pointerId); } catch { /* synthetic pointer */ }
    const video = videoRef.current;
    if (scrubRelease.current !== null) cancelAnimationFrame(scrubRelease.current);
    scrubRelease.current = null;
    scrubStart.current = video?.currentTime ?? null;
    seekTo(event);
    if (video && !video.paused) {
      scrubResume.current = true;
      video.pause();
    }
    setScrubbing(true);
  };
  const endScrub = () => {
    // A native range change can arrive after pointerup in the same frame.
    if (scrubStart.current !== null && scrubRelease.current === null) {
      scrubRelease.current = requestAnimationFrame(() => {
        scrubStart.current = null;
        scrubRelease.current = null;
      });
    }
    if (scrubResume.current) {
      scrubResume.current = false;
      void videoRef.current?.play().catch(() => {});
    }
    setScrubbing(false);
  };
  const like = (at?: { x: number; y: number }) => {
    if (!onLike) {toggle(); return;}
    onLike();
    // Reels: the heart pops where the finger tapped; elsewhere it stays centred.
    setHeart({ x: at?.x ?? 0.5, y: at?.y ?? 0.5, id: Date.now() });
    clearTimeout(heartTimer.current);
    heartTimer.current = setTimeout(() => setHeart(null), reels ? 1000 : 800);
  };
  const cancelHold = () => {
    clearTimeout(holdTimer.current);
    if (videoRef.current) videoRef.current.playbackRate = rateRef.current;
    if (holdResume.current) {
      holdResume.current = false;
      void videoRef.current?.play().catch(() => {});
    }
    setHolding(false);
    setHoldKind(null);
    // A press in flight ends: the HUD comes back on release (the parent's
    // onHudPressChange(false) handler re-arms it). Taps never broadcast.
    if (hudPressed.current) {
      hudPressed.current = false;
      hudPressRef.current?.(false);
    }
  };
  /** Release velocity over the trailing samples, signed like dy (px/ms). */
  const releaseVelocity = (samples: Array<{ y: number; t: number }>) => {
    if (samples.length < 2) return 0;
    const windowStart = samples[samples.length - 1].t - 120;
    let first = samples[0];
    for (const sample of samples) {
      if (sample.t >= windowStart) {
        first = sample;
        break;
      }
    }
    const last = samples[samples.length - 1];
    const dt = last.t - first.t;
    if (dt <= 0) return 0;
    return (last.y - first.y) / dt;
  };
  /**
   * Finish a drag-reported gesture. Returns true when the parent consumed
   * the gesture (caller must skip the legacy swipe/tap branches).
   */
  const endDragGesture = (cancelled: boolean) => {
    const start = gesture.current;
    gesture.current = null;
    cancelHold();
    if (!start || !start.engaged || !dragEnabledRef.current) return false;
    dragEndRef.current?.({
      dy: start.lastDy,
      velocity: cancelled ? 0 : releaseVelocity(start.samples),
      cancelled,
    });
    return true;
  };
  const pinchSpan = () => {
    const [a, b] = [...pointers.current.values()];
    return a && b ? Math.hypot(a.x - b.x, a.y - b.y) : 0;
  };
  /** A second finger lands: the one-finger gesture (tap, hold, drag) is over. */
  const startPinch = () => {
    clearTimeout(tapTimer.current);
    tapTimer.current = undefined;
    endDragGesture(true);
    gesture.current = null;
    const span = pinchSpan();
    if (span <= 0 || pinch.current) return;
    pinch.current = { span };
    pinchStartRef.current?.();
  };
  const trackPinch = () => {
    const state = pinch.current;
    if (!state) return;
    const [a, b] = [...pointers.current.values()];
    pinchUpdateRef.current?.(pinchSpan() / state.span, a && b ? { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } : { x: 0, y: 0 });
  };
  const releasePointer = (pointerId: number, cancelled = false) => {
    pointers.current.delete(pointerId);
    if (pointers.current.size < 2 && pinch.current) {
      pinch.current = null;
      pinchEndRef.current?.(cancelled);
    }
  };
  useEffect(() => {
    const video = videoRef.current;
    if (!video || !reels) return;
    video.loop = !autoScroll;
    // Leaving Reels (a wider window) restores the immersive player's loop.
    return () => { video.loop = true; };
  }, [reels, autoScroll, videoRef]);
  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    // The parent holds its HUD up while the clip is paused and arms the hide
    // timer when playback resumes. Announce the state on mount as well, so a
    // still-loading or autoplay-blocked element keeps the HUD up.
    let announcedPaused: boolean | null = null;
    if (reelsRef.current && reelsSound.muted) (soundRef?.current || video).muted = true;
    // Auto-scroll needs the end of the clip: the native loop never ends.
    video.loop = !(reelsRef.current && autoScrollRef.current);
    const sync = () => {
      setMuted((soundRef?.current || video).muted);
      setDuration(Number.isFinite(video.duration) ? video.duration : 0);
      setNativeFullscreen(typeof (video as FullscreenVideo).webkitEnterFullscreen !== 'function'
        ? 'unavailable' : video.readyState >= HTMLMediaElement.HAVE_METADATA ? 'ready' : 'pending');
      setProgress(video.currentTime || 0);
      if (announcedPaused !== video.paused) {
        announcedPaused = video.paused;
        hudPauseRef.current?.(video.paused);
      }
    };
    const events = [
      "play",
      "pause",
      "volumechange",
      "timeupdate",
      "loadedmetadata",
      "durationchange",
      "ended",
      "emptied",
    ];
    events.forEach((event) => video.addEventListener(event, sync));
    // Reels loop like Instagram; with auto-scroll the next clip comes instead.
    const onEnded = () => {
      if (!reelsRef.current) return;
      if (autoScrollRef.current) {
        navigateRef.current?.(1);
        return;
      }
      video.currentTime = 0;
      void video.play().catch(() => {});
    };
    video.addEventListener('ended', onEnded);
    const syncFullscreen = () => setFullscreen(
      document.fullscreenElement === controlsRef.current?.parentElement || !!(video as FullscreenVideo).webkitDisplayingFullscreen,
    );
    document.addEventListener('fullscreenchange', syncFullscreen);
    video.addEventListener('webkitbeginfullscreen', syncFullscreen);
    video.addEventListener('webkitendfullscreen', syncFullscreen);
    const sound = soundRef?.current;
    if (sound && sound !== video) sound.addEventListener('volumechange', sync);
    sync();
    return () => {
      if (sound && sound !== video) sound.removeEventListener('volumechange', sync);
      events.forEach((event) => video.removeEventListener(event, sync));
      video.removeEventListener('ended', onEnded);
      document.removeEventListener('fullscreenchange', syncFullscreen);
      video.removeEventListener('webkitbeginfullscreen', syncFullscreen);
      video.removeEventListener('webkitendfullscreen', syncFullscreen);
      clearTimeout(holdTimer.current);
      clearTimeout(tapTimer.current);
      clearTimeout(heartTimer.current);
      if (hudPressed.current) {
        hudPressed.current = false;
        hudPressRef.current?.(false);
      }
      video.playbackRate = rateRef.current;
    };
  }, [videoRef, soundRef]);

  return (
    <>
      <button
        type="button"
        ref={controlsRef}
        className="clip-gesture"
        aria-label={gestureOnly ? undefined : showsPaused || failed ? t('clipViewer.play') : t('clipViewer.pause')}
        aria-hidden={gestureOnly || undefined}
        tabIndex={gestureOnly ? -1 : undefined}
        onKeyDown={handleKeyboard}
        onContextMenu={(event) => event.preventDefault()}
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          try { event.currentTarget.setPointerCapture?.(event.pointerId); } catch { /* a pointer the page no longer tracks */ }
          // A primary pointer lands only when no other finger touches the
          // screen. Anything still listed lost its release (iOS drops some
          // during a page change); kept, it would turn this swipe into a pinch.
          if (event.isPrimary && pointers.current.size) {
            pointers.current.clear();
            if (pinch.current) {
              pinch.current = null;
              pinchEndRef.current?.(true);
            }
          }
          pointers.current.set(event.pointerId, {
            x: event.clientX,
            y: event.clientY,
          });
          if (pointers.current.size >= 2) {
            startPinch();
            return;
          }
          if (!event.isPrimary) return;
          gesture.current = {
            x: event.clientX,
            y: event.clientY,
            held: false,
            restoringSound: autoMuted && videoRef.current?.paused === false,
            moved: false,
            engaged: false,
            lastDy: 0,
            samples: [{ y: event.clientY, t: performance.now() }],
          };
          const bounds = event.currentTarget.getBoundingClientRect();
          const edge = !reels || bounds.width <= 0
            || Math.abs((event.clientX - bounds.left) / bounds.width - 0.5) > 0.28;
          holdTimer.current = setTimeout(() => {
            if (!gesture.current || gesture.current.moved) return;
            clearTimeout(tapTimer.current);
            tapTimer.current = undefined;
            gesture.current.held = true;
            const video = videoRef.current;
            // Reels: a paused clip has nothing to speed up; the hold just clears.
            if (edge && !(reels && video?.paused)) {
              if (video) video.playbackRate = 2;
              setHoldKind('speed');
            } else {
              // Reels: holding the middle pauses and clears the overlays.
              if (video && !video.paused) {
                holdResume.current = true;
                video.pause();
              }
              setHoldKind('pause');
            }
            setHolding(true);
            // Sustained press: the HUD clears until the finger releases.
            hudPressed.current = true;
            hudPressRef.current?.(true);
          }, 350);
        }}
        onPointerMove={(event) => {
          if (pointers.current.has(event.pointerId)) {
            pointers.current.set(event.pointerId, {
              x: event.clientX,
              y: event.clientY,
            });
          }
          if (pinch.current) {
            trackPinch();
            return;
          }
          if (!event.isPrimary) return;
          const start = gesture.current;
          if (!start) return;
          const dy = event.clientY - start.y;
          const dx = event.clientX - start.x;
          if (!start.moved && Math.hypot(dx, dy) > 12) {
            start.moved = true;
            cancelHold();
          }
          start.samples.push({ y: event.clientY, t: performance.now() });
          if (start.samples.length > 6) start.samples.shift();
          if (
            dragEnabledRef.current &&
            !start.engaged &&
            !start.held &&
            Math.abs(dy) > DRAG_ENGAGE_PX &&
            Math.abs(dy) > Math.abs(dx) * 1.3
          ) {
            start.engaged = true;
            start.moved = true;
            cancelHold();
          }
          if (start.engaged) {
            start.lastDy = dy;
            dragUpdateRef.current?.(dy);
          }
        }}
        onPointerCancel={(event) => {
          releasePointer(event.pointerId, true);
          endDragGesture(true);
        }}
        onLostPointerCapture={(event) => {
          // A real release fires pointerup first (gesture already cleared);
          // only a capture loss mid-drag counts as a cancellation.
          releasePointer(event.pointerId, true);
          endDragGesture(true);
        }}
        onPointerUp={(event) => {
          releasePointer(event.pointerId);
          if (!event.isPrimary) return;
          const start = gesture.current;
          gesture.current = null;
          cancelHold();
          if (!start || start.held) return;
          // Feed-pager drags are owned by the parent: it followed the finger
          // live and decides commit vs spring-back from dy + velocity.
          if (start.engaged && dragEnabledRef.current) {
            clearTimeout(tapTimer.current);
            tapTimer.current = undefined;
            dragEndRef.current?.({
              dy: event.clientY - start.y,
              velocity: releaseVelocity([
                ...start.samples,
                { y: event.clientY, t: performance.now() },
              ]),
              cancelled: false,
            });
            return;
          }
          const dy = event.clientY - start.y;
          const dx = event.clientX - start.x;
          if (Math.abs(dy) > 65 && Math.abs(dy) > Math.abs(dx) * 1.3) {
            clearTimeout(tapTimer.current);
            tapTimer.current = undefined;
            onNavigate?.(dy < 0 ? 1 : -1);
            return;
          }
          if (start.moved) return;
          if (tapTimer.current) {
            clearTimeout(tapTimer.current);
            tapTimer.current = undefined;
            const box = event.currentTarget.getBoundingClientRect();
            like(box.width > 0 ? { x: (event.clientX - box.left) / box.width, y: (event.clientY - box.top) / box.height } : undefined);
          } else {
            if (!start.restoringSound) onUserTap?.();
            const { clientX, clientY } = event;
            tapTimer.current = setTimeout(() => {
              tapTimer.current = undefined;
              if (tapAtRef.current?.(clientX, clientY)) return;
              // A tap that restored autoplay audio should leave the clip running.
              if (!start.restoringSound) toggle();
            }, 260);
          }
        }}
        onClick={(event) => {
          if (event.detail === 0) toggle();
        }}
      >
        {showPlay && holdKind !== 'pause' && (
          <span className="clip-play-indicator">
            <Play size={48} strokeWidth={3} fill="currentColor" />
          </span>
        )}
        {showWait && (
          <span className="clip-wait-indicator" role="status" aria-label={t('clipViewer.buffering')} data-state={mediaState}>
            <span className="clip-loading-ring" aria-hidden="true" />
          </span>
        )}
        {heart && (
          <Heart key={heart.id} className="clip-heart" size={reels ? 96 : 84} fill="currentColor"
            style={reels ? { left: `${heart.x * 100}%`, top: `${heart.y * 100}%` } : undefined} />
        )}
        {holding && holdKind !== 'pause' && <span className="clip-speed-indicator">{t('clipViewer.holdSpeed', { rate: fmtRate(2) })}</span>}
      </button>
      {/* Instagram (2026): a tap pauses and puts the speaker above the play
          glyph; while playing muted, a small badge stays in the corner. */}
      {reels && mediaPresented && (muted || (showPlay && holdKind !== 'pause')) && (
        <button type="button" className={`reels-mute${showPlay && holdKind !== 'pause' ? ' is-paused' : ''}`}
          aria-label={muted ? t('clipViewer.unmute') : t('clipViewer.mute')} data-sound-toggle
          onClick={toggleMute}>
          {muted ? <VolumeX size={showPlay ? 22 : 16} /> : <Volume2 size={22} />}
        </button>
      )}
      {reels && mediaPresented && sheetMuteSlot && createPortal(
        <button type="button" className="reels-sheet-mute" aria-label={muted ? t('clipViewer.unmute') : t('clipViewer.mute')} data-sound-toggle onClick={toggleMute}>
          {muted ? <VolumeX size={16} /> : <Volume2 size={16} />}
        </button>,
        sheetMuteSlot,
      )}
      {reels && mediaPresented && (
        <div className={`reels-progress${scrubbing ? ' is-scrubbing' : ''}`}>
          {scrubbing && (
            <span className="reels-progress-time" aria-hidden="true">
              {clock(progress)} / {displayDuration ? clock(displayDuration) : '–:––'}
            </span>
          )}
          <input
            type="range"
            aria-label={t('clipViewer.videoPosition')}
            min={0}
            max={duration || 1}
            step={0.01}
            value={progress}
            disabled={!duration}
            style={{ '--clip-progress': `${duration ? (progress / duration) * 100 : 0}%` } as React.CSSProperties}
            onPointerDown={startScrub}
            onPointerMove={(event) => { if (scrubbing) seekTo(event); }}
            onPointerUp={endScrub}
            onPointerCancel={endScrub}
            onBlur={endScrub}
            onKeyDown={() => { scrubStart.current = null; }}
            onChange={(event) => {
              // Touch browsers may still emit native input during a custom scrub.
              if (videoRef.current && scrubStart.current === null) {
                seek(videoRef.current, Number(event.target.value));
              }
            }}
          />
        </div>
      )}
      {!reels && mediaPresented && (
        <div className="clip-transport">
          <button
            type="button"
            className="clip-hud-button"
            aria-label={(showsPaused || failed) && !transportWait ? t('clipViewer.resume') : t('clipViewer.pause')}
            disabled={failed}
            onClick={toggle}
          >
            {transportWait
              ? <span className="clip-hud-wait" aria-hidden="true" />
              : showsPaused || failed
                ? <Play size={18} strokeWidth={3} fill="currentColor" />
                : <Pause size={18} strokeWidth={3} fill="currentColor" />}
          </button>
          <div className="clip-scrub">
            <span className="clip-time">
              {clock(progress)} / {displayDuration === null ? '–:––' : clock(displayDuration ?? 0)}
            </span>
            <input
              className="clip-progress"
              type="range"
              aria-label={t('clipViewer.videoPosition')}
              min={0}
              max={duration || 1}
              step={0.01}
              value={progress}
              disabled={!duration}
              style={{ '--clip-progress': `${duration ? (progress / duration) * 100 : 0}%` } as React.CSSProperties}
              onChange={(event) => {
                if (videoRef.current)
                  seek(videoRef.current, Number(event.target.value));
              }}
            />
          </div>
          {onPlaybackRateChange && (
            <label className="clip-speed-pill">
              <span aria-hidden="true">{fmtRate(playbackRate)}</span>
              <select
                aria-label={t('clipNav.playbackSpeed')}
                value={playbackRate}
                onChange={(event) => onPlaybackRateChange(Number(event.target.value))}
              >
                {PLAYBACK_RATES.map((rate) => (
                  <option key={rate} value={rate}>
                    {fmtRate(rate)}
                  </option>
                ))}
              </select>
            </label>
          )}
          {(document.fullscreenEnabled || nativeFullscreen !== 'unavailable') && <button type="button" className="clip-hud-button"
            aria-label={t(fullscreen ? 'clipViewer.exitFullscreen' : 'clipViewer.fullscreen')} aria-pressed={fullscreen}
            disabled={!onFullscreenPending && !document.fullscreenEnabled && nativeFullscreen === 'pending'}
            title={!document.fullscreenEnabled && nativeFullscreen === 'pending' ? t('clipViewer.fullscreenAfterPlay') : undefined}
            onClick={toggleFullscreen}>{fullscreen ? <Minimize size={18} /> : <Maximize size={18} />}</button>}
          <button
            type="button"
            className="clip-hud-button"
            aria-label={muted ? t('clipViewer.unmute') : t('clipViewer.mute')}
            data-sound-toggle
            onClick={toggleMute}
          >
            {muted ? <VolumeX size={18} /> : <Volume2 size={18} />}
          </button>
        </div>
      )}
    </>
  );
}
