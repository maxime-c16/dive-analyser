import { format, isThisYear } from "date-fns";
import { diveTime } from "./diveTime";
import i18n from "../i18n";
import { appLocale } from "./dateLocale";
import { performanceScore10 } from "./performanceScoring";
import { divePositionName } from "./divePosition";
import { diveCodeName } from "../i18n/diveNames";

export type Attempt = {
  thumbhash?: string | null;
  animated_url?: string | null;
  thumb_url?: string | null;
  person_name?: string | null;
  visibility?: "public" | "private";
  federate_enabled?: boolean;
  evaluation_request?: import("../services/evaluationApi").EvaluationRequestSummary | null;
  can_manage?: boolean;
  id: number;
  dive_code: string;
  performance: string;
  performance_numeric: number;
  height: string;
  dive_datetime: string;
  history_occurred_at?: string | null;
  session_id: number;
  session_date?: string;
  is_lineup: boolean;
  is_sync: boolean;
  is_smack?: boolean;
  platform_type: string;
  position?: string | null;
  official_dd: number | null;
  phase1_performance?: string | null;
  phase2_performance?: string | null;
  raw_caption?: string | null;
  notes?: string | null;
  video_uuid?: string | null;
  diver_id?: number | null;
  /** Who is in the clip, as the player shows them. `user_id` links the
   *  profile; it is null for a diver without an account. */
  divers?: DivePerson[];
  /** Why the clip matters: the diver's first of something, or null. */
  moment?: DiveMoment | null;
};

export type DiveMoment = {
  kind: "first_dive" | "first_success" | "first_perfect" | "first_height";
  dive_code: string;
  height: string;
};

/** Who is in a dive. A synchro dive lists both partners, its representative
 * first; a partner nobody identified has no id and no name. */
export type DivePerson = {
  diver_id: number | null;
  display_name: string | null;
  /** The diver's record, when the account shown goes by a nickname. */
  diver_name?: string | null;
  user_id: number | null;
  avatar_url: string | null;
  avatar_hud?: import("../components/MemberAvatar").AvatarHud;
};

export const MODIFIERS = ["DB", "SD", "HU"] as const;
export const PERFORMANCE = ["P", "G", "M", "B", "F"] as const;

/**
 * Performance letters are the app's own F/B/M/G/P scale (also FINA entry
 * codes); their display names are localized:
 * P = Perfect/Parfait, G = Good/Bon, M = Medium/Moyen, B = Unsatisfactory/Non satisfaisant,
 * F = Failed/Manqué.
 */
export function performanceLabel(performance: string): string {
  const key: Record<string, string> = { P: "P", G: "G", M: "M", B: "B", F: "F" };
  const suffix = key[performance];
  return suffix ? i18n.t(`performance.${suffix}`) : performance;
}
export const performanceClass: Record<string, string> = {
  P: "border-emerald-400/45 bg-emerald-400/10 text-emerald-200",
  G: "border-app-accent bg-app-panel-elevated text-app-accent",
  M: "border-amber-300/40 bg-amber-300/10 text-amber-100",
  B: "border-orange-300/40 bg-orange-300/10 text-orange-100",
  F: "border-red-300/40 bg-red-300/10 text-red-100",
};

export function modifiersFor(attempt: Attempt) {
  return MODIFIERS.filter((modifier) =>
    new RegExp(`\\b${modifier}\\b`, "i").test(attempt.raw_caption || ""),
  );
}

type Rated = Pick<Attempt, "performance" | "phase1_performance" | "phase2_performance">;

/** Compact word for badges on thumbnails and strips. */
export function ratingShort(performance: string): string {
  return "PGMBF".includes(performance) && performance.length === 1
    ? i18n.t(`performanceShort.${performance}`)
    : performance;
}

/** "Take-off Good · Entry Medium" for a plongeon rated in two halves, else null. */
export function ratingPhases(attempt: Rated): string | null {
  if (!attempt.phase1_performance || !attempt.phase2_performance) return null;
  return [
    `${i18n.t("rating.takeoff")} ${performanceLabel(attempt.phase1_performance)}`,
    `${i18n.t("rating.entry")} ${performanceLabel(attempt.phase2_performance)}`,
  ].join(" · ");
}

/** What a person reads for a plongeon's rating: words, never a number (docs/SCORING.md). */
export function ratingText(attempt: Rated): string {
  const phases = ratingPhases(attempt);
  const word = performanceLabel(attempt.performance);
  return phases ? `${word} (${phases})` : word;
}

/** Internal chart position on the 0-10 axis. Never shown on a single plongeon. */
export function attemptScore(attempt: Attempt) {
  return performanceScore10(
    attempt.performance,
    attempt.phase1_performance || undefined,
    attempt.phase2_performance || undefined,
  );
}

export function attemptDate(attempt: Attempt, pattern = "d MMM yyyy") {
  return format(diveTime(attempt.dive_datetime), pattern, { locale: appLocale() });
}

/**
 * A short day ("21 nov."), with the year when it is not this one: the library
 * spans several seasons. `time` is appended after a dot ("21 nov. 2025 · 11:33").
 */
/** The dive's day; the year shows when it is not this year, or always with `alwaysYear`. */
export function attemptDay(attempt: Attempt, day = "d MMM", time = "", alwaysYear = false) {
  const at = diveTime(attempt.dive_datetime);
  const pattern = `${isThisYear(at) && !alwaysYear ? day : `${day} yyyy`}${time ? ` · ${time}` : ""}`;
  return format(at, pattern, { locale: appLocale() });
}

/** platform_type arrives as "springboard"/"platform" — display localized. */
export function platformTypeName(platformType: string): string {
  if (platformType === "springboard") return i18n.t("jargon.springboard")
  if (platformType === "platform") return i18n.t("jargon.platform")
  return platformType
}

export function attemptSummary(attempt: Attempt) {
  const phases =
    attempt.phase1_performance && attempt.phase2_performance
      ? `${attempt.phase1_performance} / ${attempt.phase2_performance}`
      : null;
  const modifiers = modifiersFor(attempt);
  return [
    attempt.height,
    platformTypeName(attempt.platform_type),
    phases,
    modifiers.join(" ") || null,
  ]
    .filter(Boolean)
    .join(" · ");
}

export function attemptDetailRows(attempt: Attempt): Array<[string, string]> {
  const decimal = (value: number) =>
    value.toLocaleString(i18n.language, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const label = (key: string) => i18n.t(`attemptDetail.${key}`);
  const rows: Array<[string, string]> = [];
  // Diver attribution is shown only when the data has a name: own-library
  // rows carry none, and nothing should ever infer the viewer from absence.
  if (attempt.person_name) rows.push([label("diver"), attempt.person_name]);
  // The full dive name, which the Reels caption cuts to one line.
  const name = diveCodeName(attempt.dive_code, i18n.language?.startsWith("fr") ? "fr" : "en");
  rows.push([label("dive"), name === attempt.dive_code ? name : `${attempt.dive_code} · ${name}`]);
  rows.push(
    [label("score"), performanceLabel(attempt.performance)],
    [label("officialDD"), attempt.official_dd != null ? decimal(attempt.official_dd) : i18n.t("attemptDetail.notDefined")],
    [
      label("phases"),
      ratingPhases(attempt) ?? i18n.t("attemptDetail.singleRating"),
    ],
    [label("height"), attempt.height],
    [label("platform"), platformTypeName(attempt.platform_type)],
    [i18n.t("analysis.position"), divePositionName(attempt.position, attempt.dive_code)],
    [i18n.t("analysis.context"), attempt.is_sync ? "SYNC" : i18n.t("analysis.individual")],
    [i18n.t("analysis.modifiers"), modifiersFor(attempt).join(", ") || i18n.t("analysis.none")],
    [i18n.t("dashboard.date"), attemptDate(attempt, "d MMMM yyyy")],
    [i18n.t("attemptDetail.rawCaption"), attempt.raw_caption || i18n.t("attemptDetail.notPreserved")],
  );
  return rows;
}
