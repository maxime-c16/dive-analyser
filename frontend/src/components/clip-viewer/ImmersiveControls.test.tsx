import { createRef } from "react";
import { render, screen, fireEvent, act } from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import ImmersiveControls from "./ImmersiveControls";
class Pointer extends MouseEvent {
  isPrimary: boolean;
  pointerId: number;
  constructor(type: string, init: PointerEventInit = {}) {
    super(type, init);
    this.isPrimary = init.isPrimary ?? true;
    this.pointerId = init.pointerId ?? 1;
  }
}
beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("PointerEvent", Pointer);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
function setup(
  rate = 0.5,
  drag: {
    dragEnabled?: boolean;
    onDragUpdate?: (dy: number) => void;
    onDragEnd?: (result: { dy: number; velocity: number; cancelled: boolean }) => void;
    onPinchStart?: () => void;
    onPinchUpdate?: (ratio: number) => void;
    onPinchEnd?: (cancelled: boolean) => void;
  } = {},
  hud: {
    onHudPauseChange?: (paused: boolean) => void;
    onHudPressChange?: (pressing: boolean) => void;
  } = {},
) {
  const video = document.createElement("video");
  video.playbackRate = rate;
  const videoRef = createRef<HTMLVideoElement>();
  Object.assign(videoRef, { current: video });
  const onLike = vi.fn(),
    onNavigate = vi.fn();
  const play = vi.spyOn(video, "play"),
    pause = vi.spyOn(video, "pause");
  const view = render(
    <ImmersiveControls
      videoRef={videoRef}
      playbackRate={rate}
      onLike={onLike}
      onNavigate={onNavigate}
      dragEnabled={drag.dragEnabled}
      onDragUpdate={drag.onDragUpdate}
      onDragEnd={drag.onDragEnd}
      onPinchStart={drag.onPinchStart}
      onPinchUpdate={drag.onPinchUpdate}
      onPinchEnd={drag.onPinchEnd}
      onHudPauseChange={hud.onHudPauseChange}
      onHudPressChange={hud.onHudPressChange}
    />,
  );
  const surface = screen.getByRole("button", { name: "Play video" });
  const down = (x = 100, y = 100) =>
    fireEvent.pointerDown(surface, { clientX: x, clientY: y, button: 0 });
  const move = (x = 100, y = 100) =>
    fireEvent.pointerMove(surface, { clientX: x, clientY: y });
  const up = (x = 100, y = 100) =>
    fireEvent.pointerUp(surface, { clientX: x, clientY: y });
  return { ...view, video, surface, onLike, onNavigate, play, pause, down, move, up };
}
it("single tap plays after the double-tap window; double tap likes without changing playback", () => {
  const t = setup();
  t.down();
  t.up();
  act(() => vi.advanceTimersByTime(270));
  expect(t.play).toHaveBeenCalledOnce();
  t.play.mockClear();
  t.down();
  t.up();
  t.down();
  t.up();
  act(() => vi.advanceTimersByTime(270));
  expect(t.onLike).toHaveBeenCalledOnce();
  expect(t.play).not.toHaveBeenCalled();
});
it("hold restores the selected speed on release, cancel and unmount without toggling playback", () => {
  const t = setup(0.75);
  t.down();
  act(() => vi.advanceTimersByTime(350));
  expect(t.video.playbackRate).toBe(2);
  t.up();
  expect(t.video.playbackRate).toBe(0.75);
  t.down();
  act(() => vi.advanceTimersByTime(350));
  fireEvent.pointerCancel(t.surface);
  expect(t.video.playbackRate).toBe(0.75);
  t.down();
  act(() => vi.advanceTimersByTime(350));
  t.unmount();
  expect(t.video.playbackRate).toBe(0.75);
  act(() => vi.advanceTimersByTime(300));
  expect(t.play).not.toHaveBeenCalled();
  expect(t.onLike).not.toHaveBeenCalled();
});
it("vertical swipes navigate once and horizontal drags do not pause", () => {
  const t = setup();
  t.down(100, 300);
  fireEvent.pointerMove(t.surface, { clientX: 100, clientY: 120 });
  t.up(100, 120);
  expect(t.onNavigate).toHaveBeenLastCalledWith(1);
  t.down(100, 100);
  t.up(100, 300);
  expect(t.onNavigate).toHaveBeenLastCalledWith(-1);
  t.down(100, 100);
  fireEvent.pointerMove(t.surface, { clientX: 300, clientY: 100 });
  t.up(300, 100);
  act(() => vi.advanceTimersByTime(300));
  expect(t.onNavigate).toHaveBeenCalledTimes(2);
  expect(t.play).not.toHaveBeenCalled();
});
it("keyboard activation plays and rejected autoplay remains actionable", async () => {
  const t = setup();
  t.play.mockRejectedValueOnce(new Error("NotAllowedError"));
  await act(async () => fireEvent.click(t.surface, { detail: 0 }));
  expect(t.play).toHaveBeenCalledOnce();
  expect(
    screen.getByRole("button", { name: "Play video" }),
  ).toBeInTheDocument();
});
it("a vertical drag reports finger travel and suppresses swipe navigation", () => {
  const onDragUpdate = vi.fn();
  const onDragEnd = vi.fn();
  const t = setup(0.5, { dragEnabled: true, onDragUpdate, onDragEnd });
  t.down(100, 300);
  t.move(100, 250);
  t.move(100, 200);
  expect(onDragUpdate).toHaveBeenLastCalledWith(-100);
  expect(onDragUpdate.mock.calls.length).toBeGreaterThan(1);
  t.up(100, 200);
  expect(onDragEnd).toHaveBeenCalledTimes(1);
  const result = onDragEnd.mock.calls[0][0];
  expect(result.dy).toBe(-100);
  expect(result.cancelled).toBe(false);
  expect(t.onNavigate).not.toHaveBeenCalled();
  act(() => vi.advanceTimersByTime(300));
  expect(t.play).not.toHaveBeenCalled();
  expect(t.onLike).not.toHaveBeenCalled();
});
it("horizontal drift never engages the pager", () => {
  const onDragUpdate = vi.fn();
  const onDragEnd = vi.fn();
  const t = setup(0.5, { dragEnabled: true, onDragUpdate, onDragEnd });
  t.down(100, 100);
  fireEvent.pointerMove(t.surface, { clientX: 300, clientY: 110 });
  t.up(300, 110);
  expect(onDragUpdate).not.toHaveBeenCalled();
  expect(onDragEnd).not.toHaveBeenCalled();
  expect(t.onNavigate).not.toHaveBeenCalled();
});
it("cancelling mid-drag reports a cancelled end for spring-back", () => {
  const onDragUpdate = vi.fn();
  const onDragEnd = vi.fn();
  const t = setup(0.5, { dragEnabled: true, onDragUpdate, onDragEnd });
  t.down(100, 300);
  t.move(100, 200);
  expect(onDragUpdate).toHaveBeenCalled();
  fireEvent.pointerCancel(t.surface);
  expect(onDragEnd).toHaveBeenCalledTimes(1);
  expect(onDragEnd.mock.calls[0][0]).toMatchObject({ dy: -100, velocity: 0, cancelled: true });
  expect(t.onNavigate).not.toHaveBeenCalled();
});
it("taps still toggle playback while drag mode is enabled", () => {
  const onDragUpdate = vi.fn();
  const onDragEnd = vi.fn();
  const t = setup(0.5, { dragEnabled: true, onDragUpdate, onDragEnd });
  t.down();
  t.up();
  act(() => vi.advanceTimersByTime(270));
  expect(t.play).toHaveBeenCalledOnce();
  expect(onDragUpdate).not.toHaveBeenCalled();
  expect(onDragEnd).not.toHaveBeenCalled();
});

// Two fingers: finger 1 is the primary pointer, finger 2 a secondary one.
const finger = (id: number, x: number, y: number) => ({
  pointerId: id,
  isPrimary: id === 1,
  clientX: x,
  clientY: y,
  button: 0,
});
it("a pinch reports live span ratios and ends once, without tap, like or drag side effects", () => {
  const onDragEnd = vi.fn();
  const onPinchStart = vi.fn();
  const onPinchUpdate = vi.fn();
  const onPinchEnd = vi.fn();
  const t = setup(0.5, {
    dragEnabled: true,
    onDragEnd,
    onPinchStart,
    onPinchUpdate,
    onPinchEnd,
  });
  fireEvent.pointerDown(t.surface, finger(1, 100, 300));
  fireEvent.pointerDown(t.surface, finger(2, 300, 300));
  expect(onPinchStart).toHaveBeenCalledOnce();
  fireEvent.pointerMove(t.surface, finger(2, 250, 300));
  expect(onPinchUpdate).toHaveBeenLastCalledWith(0.75, { x: 175, y: 300 });
  fireEvent.pointerMove(t.surface, finger(2, 400, 300));
  expect(onPinchUpdate).toHaveBeenLastCalledWith(1.5, { x: 250, y: 300 });
  expect(onPinchEnd).not.toHaveBeenCalled();
  fireEvent.pointerUp(t.surface, finger(2, 400, 300));
  expect(onPinchEnd).toHaveBeenCalledOnce();
  expect(onPinchEnd).toHaveBeenCalledWith(false);
  fireEvent.pointerUp(t.surface, finger(1, 100, 300));
  expect(onPinchEnd).toHaveBeenCalledOnce();
  expect(onPinchStart).toHaveBeenCalledOnce();
  act(() => vi.advanceTimersByTime(400));
  expect(t.play).not.toHaveBeenCalled();
  expect(t.onLike).not.toHaveBeenCalled();
  expect(t.onNavigate).not.toHaveBeenCalled();
  expect(onDragEnd).not.toHaveBeenCalled();
});
it("a cancelled pinch ends as cancelled", () => {
  const onPinchEnd = vi.fn();
  const t = setup(0.5, { onPinchEnd });
  fireEvent.pointerDown(t.surface, finger(1, 100, 300));
  fireEvent.pointerDown(t.surface, finger(2, 300, 300));
  fireEvent.pointerCancel(t.surface, finger(2, 300, 300));
  expect(onPinchEnd).toHaveBeenCalledOnce();
  expect(onPinchEnd).toHaveBeenCalledWith(true);
});
it("a second finger landing mid-drag cancels the feed drag instead of paging", () => {
  const onDragUpdate = vi.fn();
  const onDragEnd = vi.fn();
  const t = setup(0.5, { dragEnabled: true, onDragUpdate, onDragEnd });
  fireEvent.pointerDown(t.surface, finger(1, 100, 300));
  fireEvent.pointerMove(t.surface, finger(1, 100, 200));
  expect(onDragUpdate).toHaveBeenCalled();
  fireEvent.pointerDown(t.surface, finger(2, 300, 200));
  expect(onDragEnd).toHaveBeenCalledOnce();
  expect(onDragEnd.mock.calls[0][0]).toMatchObject({ cancelled: true });
  onDragUpdate.mockClear();
  fireEvent.pointerMove(t.surface, finger(1, 100, 100));
  expect(onDragUpdate).not.toHaveBeenCalled();
  fireEvent.pointerUp(t.surface, finger(2, 300, 200));
  fireEvent.pointerUp(t.surface, finger(1, 100, 100));
  expect(onDragEnd).toHaveBeenCalledOnce();
  expect(t.onNavigate).not.toHaveBeenCalled();
});
it("a swipe after a lost finger release pages instead of pinching", () => {
  const onDragEnd = vi.fn();
  const onPinchStart = vi.fn();
  const t = setup(0.5, { dragEnabled: true, onDragEnd, onPinchStart });
  // The last swipe's release never reached the surface.
  fireEvent.pointerDown(t.surface, finger(1, 100, 300));
  // The next swipe is a new primary touch with another id.
  fireEvent.pointerDown(t.surface, { ...finger(7, 120, 400), isPrimary: true });
  expect(onPinchStart).not.toHaveBeenCalled();
  fireEvent.pointerMove(t.surface, { ...finger(7, 120, 300), isPrimary: true });
  fireEvent.pointerMove(t.surface, { ...finger(7, 120, 150), isPrimary: true });
  fireEvent.pointerUp(t.surface, { ...finger(7, 120, 150), isPrimary: true });
  expect(onPinchStart).not.toHaveBeenCalled();
  expect(onDragEnd).toHaveBeenCalledOnce();
  expect(onDragEnd.mock.calls[0][0]).toMatchObject({ cancelled: false, dy: -250 });
});
it("a lost release in the middle of a pinch ends it once the next touch starts", () => {
  const onPinchStart = vi.fn();
  const onPinchEnd = vi.fn();
  const t = setup(0.5, { onPinchStart, onPinchEnd });
  fireEvent.pointerDown(t.surface, finger(1, 100, 300));
  fireEvent.pointerDown(t.surface, finger(2, 300, 300));
  expect(onPinchStart).toHaveBeenCalledOnce();
  // Neither finger's release arrived; a fresh one-finger tap follows.
  fireEvent.pointerDown(t.surface, { ...finger(9, 150, 150), isPrimary: true });
  expect(onPinchEnd).toHaveBeenCalledOnce();
  expect(onPinchEnd).toHaveBeenCalledWith(true);
  fireEvent.pointerUp(t.surface, { ...finger(9, 150, 150), isPrimary: true });
  act(() => vi.advanceTimersByTime(270));
  expect(t.play).toHaveBeenCalledOnce();
  expect(onPinchStart).toHaveBeenCalledOnce();
});
it("a single tap the owner uses (caption under the finger) leaves playback alone", () => {
  const video = document.createElement("video");
  const videoRef = createRef<HTMLVideoElement>();
  Object.assign(videoRef, { current: video });
  const play = vi.spyOn(video, "play");
  const onTapAt = vi.fn((_x: number, y: number) => y > 500);
  render(<ImmersiveControls videoRef={videoRef} playbackRate={1} onLike={vi.fn()} onTapAt={onTapAt} />);
  const surface = screen.getByRole("button", { name: "Play video" });
  fireEvent.pointerDown(surface, { clientX: 40, clientY: 600, button: 0 });
  fireEvent.pointerUp(surface, { clientX: 40, clientY: 600 });
  act(() => vi.advanceTimersByTime(270));
  expect(onTapAt).toHaveBeenLastCalledWith(40, 600);
  expect(play).not.toHaveBeenCalled();
  fireEvent.pointerDown(surface, { clientX: 40, clientY: 200, button: 0 });
  fireEvent.pointerUp(surface, { clientX: 40, clientY: 200 });
  act(() => vi.advanceTimersByTime(270));
  expect(play).toHaveBeenCalledOnce();
  // A double tap still likes and never asks the owner.
  onTapAt.mockClear();
  fireEvent.pointerDown(surface, { clientX: 40, clientY: 600, button: 0 });
  fireEvent.pointerUp(surface, { clientX: 40, clientY: 600 });
  fireEvent.pointerDown(surface, { clientX: 40, clientY: 600, button: 0 });
  fireEvent.pointerUp(surface, { clientX: 40, clientY: 600 });
  act(() => vi.advanceTimersByTime(270));
  expect(onTapAt).not.toHaveBeenCalled();
});
it("a normal one-finger tap still works after a pinch ended", () => {
  const t = setup();
  fireEvent.pointerDown(t.surface, finger(1, 100, 300));
  fireEvent.pointerDown(t.surface, finger(2, 300, 300));
  fireEvent.pointerUp(t.surface, finger(2, 300, 300));
  fireEvent.pointerUp(t.surface, finger(1, 100, 300));
  t.down();
  t.up();
  act(() => vi.advanceTimersByTime(270));
  expect(t.play).toHaveBeenCalledOnce();
});

// ---- Auto-hiding HUD signals ----

it("reports a deliberate play or pause from every transport surface", () => {
  const onUserPlayIntent = vi.fn();
  const onUserPauseIntent = vi.fn();
  const video = document.createElement("video");
  const videoRef = createRef<HTMLVideoElement>();
  Object.assign(videoRef, { current: video });
  const play = vi.spyOn(video, "play");
  const pause = vi.spyOn(video, "pause");
  render(
    <ImmersiveControls
      videoRef={videoRef}
      playbackRate={1}
      onUserPlayIntent={onUserPlayIntent}
      onUserPauseIntent={onUserPauseIntent}
    />,
  );
  // The element starts paused: the transport (and the surface click) plays.
  fireEvent.click(screen.getByRole("button", { name: "Resume playback" }));
  expect(onUserPlayIntent).toHaveBeenCalledOnce();
  expect(onUserPauseIntent).not.toHaveBeenCalled();
  expect(play).toHaveBeenCalledOnce();
  // A tap on the video surface toggles through the same funnel: now it
  // pauses, and the pause intent is what the parent's latch receives.
  Object.defineProperty(video, "paused", { configurable: true, get: () => false });
  fireEvent.play(video);
  const surface = screen.getAllByRole("button", { name: "Pause video" })[0];
  fireEvent.pointerDown(surface, { clientX: 100, clientY: 100, button: 0 });
  fireEvent.pointerUp(surface, { clientX: 100, clientY: 100 });
  act(() => vi.advanceTimersByTime(270));
  expect(onUserPauseIntent).toHaveBeenCalledOnce();
  expect(onUserPlayIntent).toHaveBeenCalledOnce();
  expect(pause).toHaveBeenCalledOnce();
});

it("announces the element's initial paused state once, then every real change", () => {
  const onHudPauseChange = vi.fn();
  const t = setup(0.5, {}, { onHudPauseChange });
  // jsdom media elements start paused: the parent holds its HUD up right
  // away, which also covers autoplay-blocked and still-loading elements.
  expect(onHudPauseChange).toHaveBeenCalledTimes(1);
  expect(onHudPauseChange).toHaveBeenCalledWith(true);
  // Playback starts while the element is paused=false: announced once.
  Object.defineProperty(t.video, "paused", {
    configurable: true,
    get: () => false,
  });
  fireEvent.play(t.video);
  expect(onHudPauseChange).toHaveBeenLastCalledWith(false);
  // Repeated events with an unchanged state stay silent.
  fireEvent.play(t.video);
  expect(onHudPauseChange).toHaveBeenCalledTimes(2);
  // Pausing again flips the announcement back.
  Object.defineProperty(t.video, "paused", {
    configurable: true,
    get: () => true,
  });
  fireEvent.pause(t.video);
  expect(onHudPauseChange).toHaveBeenLastCalledWith(true);
  expect(onHudPauseChange).toHaveBeenCalledTimes(3);
});

it("a sustained press announces itself once and releases on pointer up", () => {
  const onHudPressChange = vi.fn();
  const t = setup(0.5, {}, { onHudPressChange });
  expect(onHudPressChange).not.toHaveBeenCalled();
  t.down();
  act(() => vi.advanceTimersByTime(350));
  expect(onHudPressChange).toHaveBeenCalledTimes(1);
  expect(onHudPressChange).toHaveBeenLastCalledWith(true);
  t.up();
  expect(onHudPressChange).toHaveBeenCalledTimes(2);
  expect(onHudPressChange).toHaveBeenLastCalledWith(false);
  // A subsequent tap that never reaches the hold threshold stays silent.
  t.down();
  t.up();
  expect(onHudPressChange).toHaveBeenCalledTimes(2);
});

it("movement, cancellation and unmount during a hold release the press", () => {
  const onHudPressChange = vi.fn();
  const t = setup(0.5, {}, { onHudPressChange });
  t.down();
  act(() => vi.advanceTimersByTime(350));
  // More than 12px of travel cancels the hold: the press ends too.
  fireEvent.pointerMove(t.surface, { clientX: 100, clientY: 130 });
  expect(onHudPressChange).toHaveBeenLastCalledWith(false);
  // A cancelled finger releases the press as well.
  t.down();
  act(() => vi.advanceTimersByTime(350));
  fireEvent.pointerCancel(t.surface);
  expect(onHudPressChange).toHaveBeenLastCalledWith(false);
  // Unmounting mid-press must not strand the parent in a dismissed HUD.
  const calls = onHudPressChange.mock.calls.length;
  t.down();
  act(() => vi.advanceTimersByTime(350));
  t.unmount();
  expect(onHudPressChange).toHaveBeenCalledTimes(calls + 2);
  expect(onHudPressChange).toHaveBeenLastCalledWith(false);
});

it("shows play when a non-looping video ends and updates duration changes", () => {
  const t = setup();
  Object.defineProperty(t.video, "paused", { value: false, configurable: true });
  fireEvent.play(t.video);
  Object.defineProperty(t.video, "paused", { value: true, configurable: true });
  fireEvent.ended(t.video);
  expect(screen.getByRole("button", { name: "Play video" })).toBeInTheDocument();
  Object.defineProperty(t.video, "duration", { value: 120, configurable: true });
  fireEvent.durationChange(t.video);
  expect(screen.getByRole("slider")).toHaveAttribute("max", "120");
});

it('seeks and mutes from the focused video surface without reaching viewer navigation', () => {
  const t = setup();
  Object.defineProperty(t.video, 'duration', { value: 12, configurable: true });
  t.video.currentTime = 10;
  fireEvent.keyDown(t.surface, { key: 'ArrowRight' });
  expect(t.video.currentTime).toBe(12);
  fireEvent.keyDown(t.surface, { key: 'ArrowLeft' });
  expect(t.video.currentTime).toBe(7);
  fireEvent.keyDown(t.surface, { key: 'm' });
  expect(t.video.muted).toBe(true);
  fireEvent.keyDown(t.surface, { key: 'ArrowLeft', ctrlKey: true });
  expect(t.video.currentTime).toBe(7);
  expect(t.onNavigate).not.toHaveBeenCalled();
});

it('requests fullscreen for the player including its controls', () => {
  const t = setup();
  const request = vi.fn().mockResolvedValue(undefined);
  t.surface.parentElement!.requestFullscreen = request;
  fireEvent.keyDown(t.surface, { key: 'f' });
  expect(request).toHaveBeenCalledOnce();
});

it('shows a duration hint without enabling seeking before metadata', () => {
  const videoRef = { current: document.createElement('video') };
  const { rerender } = render(<ImmersiveControls videoRef={videoRef} playbackRate={1} durationHint={3665} />);
  expect(screen.getByText('0:00 / 1:01:05')).toBeVisible();
  expect(screen.getByRole('slider')).toBeDisabled();
  rerender(<ImmersiveControls videoRef={videoRef} playbackRate={1} durationHint={null} />);
  expect(screen.getByText('0:00 / –:––')).toBeVisible();
  Object.defineProperty(videoRef.current, 'duration', { value: 12 });
  fireEvent.loadedMetadata(videoRef.current);
  expect(screen.getByText('0:00 / 0:12')).toBeVisible();
  expect(screen.getByRole('slider')).toBeEnabled();
});

it('offers WebKit fullscreen once metadata is loaded and handles a rejected presentation', () => {
  const videoRef = { current: document.createElement('video') };
  const native = vi.fn(() => { throw new DOMException('The video is not available', 'InvalidStateError'); });
  const exit = vi.fn();
  const hint = vi.fn();
  Object.assign(videoRef.current, { webkitEnterFullscreen: native, webkitExitFullscreen: exit });
  Object.defineProperty(document, 'fullscreenEnabled', { value: false, configurable: true });
  const { rerender } = render(<ImmersiveControls videoRef={videoRef} playbackRate={1} />);
  expect(screen.getByRole('button', { name: 'Fullscreen' })).toBeDisabled();
  fireEvent.keyDown(screen.getByRole('button', { name: 'Play video' }), { key: 'f' });
  expect(native).not.toHaveBeenCalled();
  rerender(<ImmersiveControls videoRef={videoRef} playbackRate={1} onFullscreenPending={hint} />);
  fireEvent.click(screen.getByRole('button', { name: 'Fullscreen' }));
  expect(hint).toHaveBeenCalledOnce();
  expect(native).not.toHaveBeenCalled();
  Object.defineProperty(videoRef.current, 'readyState', { value: HTMLMediaElement.HAVE_METADATA });
  fireEvent.loadedMetadata(videoRef.current);
  fireEvent.click(screen.getByRole('button', { name: 'Fullscreen' }));
  expect(native).toHaveBeenCalledOnce();
  Object.assign(videoRef.current, { webkitDisplayingFullscreen: true });
  fireEvent.keyDown(screen.getByRole('button', { name: 'Play video' }), { key: 'f' });
  expect(exit).toHaveBeenCalledOnce();
  Reflect.deleteProperty(document, 'fullscreenEnabled');
});

function mediaElement(init: { paused: boolean; readyState: number }) {
  const video = document.createElement('video');
  const state = { ...init, error: null as MediaError | null, currentTime: 0 };
  Object.defineProperty(video, 'paused', { configurable: true, get: () => state.paused });
  Object.defineProperty(video, 'readyState', { configurable: true, get: () => state.readyState });
  Object.defineProperty(video, 'error', { configurable: true, get: () => state.error });
  Object.defineProperty(video, 'currentTime', { configurable: true, get: () => state.currentTime, set: (v: number) => { state.currentTime = v; } });
  const load = vi.spyOn(video, 'load');
  const play = vi.spyOn(video, 'play').mockResolvedValue(undefined);
  const pause = vi.spyOn(video, 'pause').mockImplementation(() => { state.paused = true; fireEvent(video, new Event('pause')); });
  return { video, state, load, play, pause, ref: { current: video } };
}

it('shows a ring, not ⏸ or ▶, while a playing clip waits for data, and a tap only pauses', () => {
  const m = mediaElement({ paused: false, readyState: HTMLMediaElement.HAVE_ENOUGH_DATA });
  const srcBefore = m.video.getAttribute('src');
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  fireEvent(m.video, new Event('playing'));
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
  expect(screen.getAllByRole('button', { name: 'Pause video' })).toHaveLength(2);

  // Mid-clip stall: the frame freezes while the element still reports playing.
  m.state.readyState = HTMLMediaElement.HAVE_CURRENT_DATA;
  fireEvent(m.video, new Event('waiting'));
  act(() => vi.advanceTimersByTime(100));
  // A short wait (seek inside the buffer) stays invisible.
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
  act(() => vi.advanceTimersByTime(400));
  expect(screen.getByRole('status', { name: 'Loading…' })).toHaveAttribute('data-state', 'buffering');
  expect(document.querySelector('.clip-play-indicator')).toBeNull();
  expect(document.querySelector('.clip-transport .lucide-pause')).toBeNull();
  expect(document.querySelector('.clip-hud-wait')).not.toBeNull();

  // Tapping the transport during the wait pauses; the source is never reloaded.
  fireEvent.click(document.querySelector('.clip-transport button')!);
  expect(m.pause).toHaveBeenCalledOnce();
  expect(m.play).not.toHaveBeenCalled();
  expect(m.load).not.toHaveBeenCalled();
  expect(m.video.getAttribute('src')).toBe(srcBefore);
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
  expect(document.querySelector('.clip-play-indicator')).not.toBeNull();
});

it('clears the ring when playback resumes, even without a playing event', () => {
  const m = mediaElement({ paused: false, readyState: HTMLMediaElement.HAVE_ENOUGH_DATA });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  fireEvent(m.video, new Event('playing'));
  fireEvent(m.video, new Event('waiting'));
  act(() => vi.advanceTimersByTime(500));
  expect(screen.getByRole('status', { name: 'Loading…' })).toBeVisible();
  m.state.currentTime = 1.2;
  fireEvent(m.video, new Event('timeupdate'));
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
  expect(document.querySelector('.clip-transport .lucide-pause')).not.toBeNull();
});

it('marks a first load as loading, and the owner can cover it with its own layer', () => {
  const m = mediaElement({ paused: false, readyState: HTMLMediaElement.HAVE_NOTHING });
  const { rerender } = render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  act(() => vi.advanceTimersByTime(500));
  expect(screen.getByRole('status', { name: 'Loading…' })).toHaveAttribute('data-state', 'loading');
  rerender(<ImmersiveControls videoRef={m.ref} playbackRate={1} waitCovered />);
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
});

it('never offers ▶ on a failed element', () => {
  const m = mediaElement({ paused: true, readyState: HTMLMediaElement.HAVE_NOTHING });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  expect(document.querySelector('.clip-play-indicator')).not.toBeNull();
  m.state.error = { code: 2 } as MediaError;
  fireEvent(m.video, new Event('error'));
  expect(document.querySelector('.clip-play-indicator')).toBeNull();
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
});

it('a frozen clock after `playing`, with no `waiting` event, still shows the ring', () => {
  const m = mediaElement({ paused: false, readyState: HTMLMediaElement.HAVE_FUTURE_DATA });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  fireEvent(m.video, new Event('playing'));
  m.state.currentTime = 0.4;
  fireEvent(m.video, new Event('timeupdate'));
  expect(document.querySelector('.clip-transport .lucide-pause')).not.toBeNull();
  // WebKit: the frame freezes, readyState stays HAVE_FUTURE_DATA, no event.
  act(() => vi.advanceTimersByTime(800));
  act(() => vi.advanceTimersByTime(450));
  expect(screen.getByRole('status', { name: 'Loading…' })).toHaveAttribute('data-state', 'buffering');
  expect(document.querySelector('.clip-transport .lucide-pause')).toBeNull();
  // The clock moves again: playing, ring gone.
  m.state.currentTime = 0.9;
  act(() => vi.advanceTimersByTime(250));
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
  expect(document.querySelector('.clip-transport .lucide-pause')).not.toBeNull();
});

it('a source reload during recovery never offers ▶, and a tap does nothing', () => {
  const m = mediaElement({ paused: false, readyState: HTMLMediaElement.HAVE_ENOUGH_DATA });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  fireEvent(m.video, new Event('play'));
  fireEvent(m.video, new Event('playing'));
  // load(): paused flips to true with no `pause` event, then emptied/loadstart.
  m.state.paused = true;
  m.state.readyState = HTMLMediaElement.HAVE_NOTHING;
  fireEvent(m.video, new Event('emptied'));
  fireEvent(m.video, new Event('loadstart'));
  act(() => vi.advanceTimersByTime(500));
  expect(document.querySelector('.clip-play-indicator')).toBeNull();
  expect(screen.getByRole('status', { name: 'Loading…' })).toHaveAttribute('data-state', 'loading');
  expect(document.querySelector('.clip-transport .clip-hud-wait')).not.toBeNull();
  fireEvent.click(document.querySelector('.clip-transport button')!);
  expect(m.play).not.toHaveBeenCalled();
  expect(m.pause).not.toHaveBeenCalled();
});

it('hides both ring and ▶ under the owner\'s recovery layer, keeping a wait icon below', () => {
  const m = mediaElement({ paused: true, readyState: HTMLMediaElement.HAVE_NOTHING });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} waitCovered />);
  fireEvent(m.video, new Event('play'));
  m.state.paused = true;
  fireEvent(m.video, new Event('emptied'));
  act(() => vi.advanceTimersByTime(500));
  expect(document.querySelector('.clip-play-indicator')).toBeNull();
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
  expect(document.querySelector('.clip-transport .clip-hud-wait')).not.toBeNull();
});

it('a cold start shows the small wait icon at once, never a ⏸ flash', () => {
  const m = mediaElement({ paused: true, readyState: HTMLMediaElement.HAVE_NOTHING });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  m.state.paused = false;
  fireEvent(m.video, new Event('play'));
  expect(document.querySelector('.clip-transport .lucide-pause')).toBeNull();
  expect(document.querySelector('.clip-transport .clip-hud-wait')).not.toBeNull();
});

it('a failed element disables the transport and ignores taps', () => {
  const m = mediaElement({ paused: false, readyState: HTMLMediaElement.HAVE_CURRENT_DATA });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  m.state.error = { code: 2 } as MediaError;
  fireEvent(m.video, new Event('error'));
  const button = document.querySelector('.clip-transport button') as HTMLButtonElement;
  expect(button).toBeDisabled();
  expect(document.querySelector('.clip-transport .lucide-pause')).toBeNull();
  fireEvent.click(screen.getAllByRole('button', { name: 'Play video' })[0]);
  expect(m.play).not.toHaveBeenCalled();
  expect(m.pause).not.toHaveBeenCalled();
});

it('a refused automatic resume after a reload gives ▶ back, and a tap plays', () => {
  const m = mediaElement({ paused: false, readyState: HTMLMediaElement.HAVE_ENOUGH_DATA });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  fireEvent(m.video, new Event('play'));
  fireEvent(m.video, new Event('playing'));
  // Recovery reload: paused flips with no `pause` event.
  m.state.paused = true;
  m.state.readyState = HTMLMediaElement.HAVE_NOTHING;
  fireEvent(m.video, new Event('emptied'));
  act(() => vi.advanceTimersByTime(500));
  expect(document.querySelector('.clip-play-indicator')).toBeNull();
  // The new source is ready; the owner's play() is refused (NotAllowedError):
  // no `play` event, the element stays paused.
  m.state.readyState = HTMLMediaElement.HAVE_ENOUGH_DATA;
  fireEvent(m.video, new Event('canplay'));
  // A tap during the grace already plays: the element can play.
  fireEvent.click(document.querySelector('.clip-transport button')!);
  expect(m.play).toHaveBeenCalledOnce();
  m.play.mockClear();
  act(() => vi.advanceTimersByTime(1000));
  expect(document.querySelector('.clip-play-indicator')).not.toBeNull();
  expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
  fireEvent.click(document.querySelector('.clip-transport button')!);
  expect(m.play).toHaveBeenCalledOnce();
});

it('a pause fired by a failed load keeps the play intent through the reload', () => {
  const m = mediaElement({ paused: false, readyState: HTMLMediaElement.HAVE_ENOUGH_DATA });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} />);
  fireEvent(m.video, new Event('play'));
  fireEvent(m.video, new Event('playing'));
  // The browser pauses the failing element before the owner's error handler runs.
  m.state.error = { code: 2 } as MediaError;
  m.state.paused = true;
  fireEvent(m.video, new Event('pause'));
  fireEvent(m.video, new Event('error'));
  // The owner reloads: error clears, data is gone.
  m.state.error = null;
  m.state.readyState = HTMLMediaElement.HAVE_NOTHING;
  fireEvent(m.video, new Event('emptied'));
  act(() => vi.advanceTimersByTime(500));
  expect(document.querySelector('.clip-play-indicator')).toBeNull();
  expect(screen.getByRole('status', { name: 'Loading…' })).toBeVisible();
});

it('under the owner\'s recovery layer a paused clip shows a wait icon, not ▶, and taps wait', () => {
  const m = mediaElement({ paused: true, readyState: HTMLMediaElement.HAVE_METADATA });
  render(<ImmersiveControls videoRef={m.ref} playbackRate={1} waitCovered />);
  expect(document.querySelector('.clip-play-indicator')).toBeNull();
  expect(document.querySelector('.clip-transport .lucide-play')).toBeNull();
  expect(document.querySelector('.clip-transport .clip-hud-wait')).not.toBeNull();
  fireEvent.click(document.querySelector('.clip-transport button')!);
  expect(m.play).not.toHaveBeenCalled();
});

it('Reels auto-scroll turns the native loop off and moves on at the end', () => {
  const video = document.createElement("video");
  video.loop = true;
  const videoRef = createRef<HTMLVideoElement>();
  Object.assign(videoRef, { current: video });
  const onNavigate = vi.fn();
  const view = render(<ImmersiveControls videoRef={videoRef} playbackRate={1} onNavigate={onNavigate} reels autoScroll />);
  expect(video.loop).toBe(false);
  fireEvent(video, new Event("ended"));
  expect(onNavigate).toHaveBeenCalledWith(1);
  view.rerender(<ImmersiveControls videoRef={videoRef} playbackRate={1} onNavigate={onNavigate} reels autoScroll={false} />);
  expect(video.loop).toBe(true);
});

it('a deliberate Reels mute follows the viewer to the next clip', async () => {
  const { reelsSound } = await import("./reelsSound");
  reelsSound.muted = false;
  const first = document.createElement("video");
  const firstRef = createRef<HTMLVideoElement>();
  Object.assign(firstRef, { current: first });
  const view = render(<ImmersiveControls videoRef={firstRef} playbackRate={1} reels />);
  fireEvent.keyDown(view.container.querySelector(".clip-gesture")!, { key: "m" });
  expect(first.muted).toBe(true);
  view.unmount();
  const next = document.createElement("video");
  const nextRef = createRef<HTMLVideoElement>();
  Object.assign(nextRef, { current: next });
  render(<ImmersiveControls videoRef={nextRef} playbackRate={1} reels />);
  expect(next.muted).toBe(true);
  reelsSound.muted = false;
});

it("Reels: scrubbing holds the clip still and plays on at release; a paused clip stays paused", () => {
  const video = document.createElement("video");
  const videoRef = { current: video };
  const play = vi.spyOn(video, "play").mockResolvedValue(undefined);
  const pause = vi.spyOn(video, "pause").mockImplementation(() => {});
  render(<ImmersiveControls videoRef={videoRef} playbackRate={1} reels />);
  Object.defineProperty(video, "duration", { value: 6, configurable: true });
  fireEvent.durationChange(video);
  const bar = screen.getByRole("slider", { name: "Video position" });
  Object.defineProperty(video, "paused", { value: false, configurable: true });
  fireEvent.pointerDown(bar);
  expect(pause).toHaveBeenCalledTimes(1);
  expect(document.querySelector(".reels-progress.is-scrubbing")).not.toBeNull();
  fireEvent.pointerUp(bar);
  expect(play).toHaveBeenCalledTimes(1);
  expect(document.querySelector(".reels-progress.is-scrubbing")).toBeNull();
  Object.defineProperty(video, "paused", { value: true, configurable: true });
  fireEvent.pointerDown(bar);
  fireEvent.pointerUp(bar);
  expect(pause).toHaveBeenCalledTimes(1);
  expect(play).toHaveBeenCalledTimes(1);
});

it("reports the exact media seek from transport keys and ignores keys on other controls", () => {
  const video = document.createElement("video");
  Object.defineProperty(video, "duration", { value: 12 });
  video.currentTime = 8;
  const onUserSeek = vi.fn();
  render(<>
    <button role="tab">Details</button>
    <ImmersiveControls videoRef={{ current: video }} playbackRate={1} onUserSeek={onUserSeek} />
  </>);
  fireEvent.keyDown(screen.getByRole("tab"), { key: "ArrowLeft" });
  expect(onUserSeek).not.toHaveBeenCalled();
  expect(video.currentTime).toBe(8);
  fireEvent.keyDown(screen.getByRole("button", { name: "Play video" }), { key: "ArrowLeft" });
  expect(onUserSeek).toHaveBeenCalledOnce();
  expect(onUserSeek).toHaveBeenCalledWith(video, 3, 8);
  expect(video.currentTime).toBe(3);
});

it("suppresses the native pointer seek while keeping the slider focused", () => {
  const video = document.createElement("video");
  Object.defineProperty(video, "duration", { value: 10 });
  video.currentTime = 8;
  const onUserSeek = vi.fn();
  render(<ImmersiveControls videoRef={{ current: video }} playbackRate={1} reels onUserSeek={onUserSeek} />);
  const slider = screen.getByRole("slider");
  vi.spyOn(slider, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 20));
  const pointer = new Pointer("pointerdown", { bubbles: true, cancelable: true, clientX: 30, button: 0 });
  fireEvent(slider, pointer);
  expect(pointer.defaultPrevented).toBe(true);
  expect(slider).toHaveFocus();
  // Chromium on touch can still emit a range input while a scrub is active.
  fireEvent.input(slider, { target: { value: '2.98' } });
  expect(video.currentTime).toBe(3);
  fireEvent.pointerUp(slider);
  fireEvent.change(slider, { target: { value: '2.97' } });
  expect(video.currentTime).toBe(3);
  expect(onUserSeek).toHaveBeenCalledOnce();
  expect(onUserSeek).toHaveBeenCalledWith(video, 3, 8);
});
