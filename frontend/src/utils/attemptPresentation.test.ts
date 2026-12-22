import { afterEach, expect, it, vi } from "vitest";
import { attemptDay, type Attempt } from "./attemptPresentation";

afterEach(() => {
  vi.useRealTimers();
});

const at = (iso: string) => ({ dive_datetime: iso }) as Attempt;

it("shows the year only for clips from another year", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-18T12:00:00"));
  expect(attemptDay(at("2026-11-21T11:33:00"), "d MMM", "HH:mm")).toMatch(/^21 \S+ · 12:33$/);
  expect(attemptDay(at("2025-11-21T11:33:00"), "d MMM", "HH:mm")).toMatch(/^21 \S+ 2025 · 12:33$/);
  expect(attemptDay(at("2025-04-07T20:05:00"), "d MMM")).toMatch(/ 2025$/);
  expect(attemptDay(at("2026-04-07T20:05:00"), "d MMM")).not.toMatch(/2026/);
});

it("the player always shows the year, even this year's", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-18T12:00:00"));
  expect(attemptDay(at("2026-12-16T18:39:00"), "d MMM", "HH:mm", true)).toMatch(/^16 \S+ 2026 · 19:39$/);
  expect(attemptDay(at("2025-05-07T17:36:00"), "d MMM", "HH:mm", true)).toMatch(/^7 \S+ 2025 · 19:36$/);
});
