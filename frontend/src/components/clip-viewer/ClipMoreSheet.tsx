import { useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { Check, ChevronLeft, ClipboardCheck, EyeOff, Gauge, Info, Maximize, MonitorPlay, PlayCircle, RotateCw, ThumbsUp, X } from "lucide-react";
import { fmtRate } from "../../utils/formatNumber";
import { useModalOverlay } from "../../utils/overlays";
import { useSheetDrag } from "./useSheetDrag";

/** The Reels speed control: five stops, slow motion first (it is a diving app). */
export const REELS_RATES = [0.25, 0.5, 1, 1.5, 2] as const;

/**
 * The Reels "more" sheet (the two-line glyph on the rail), laid out like
 * Instagram's: grouped cards of rows. "Lecture" opens the playback sheet
 * (fullscreen, speed, quality, auto-scroll); the plongeon's own pages
 * (details, evaluation) sit in the second card, the download in the first.
 */
export default function ClipMoreSheet({
  onClose,
  onOpenDetails,
  onOpenEvaluation,
  evaluationPending = false,
  playbackRate,
  onPlaybackRateChange,
  qualityRef,
  download,
  onFullscreen,
  autoScroll,
  onAutoScrollChange,
  returnFocus,
  feed,
}: {
  /** For You: explicit feedback on this clip, first in the sheet. */
  feed?: { saving?: boolean; more: boolean; onMore: () => void; onHide: () => void };
  onClose: () => void;
  /** Safari never focuses a tapped button: focus goes back here on close. */
  returnFocus?: () => HTMLElement | null;
  onOpenDetails: () => void;
  onOpenEvaluation?: () => void;
  evaluationPending?: boolean;
  playbackRate: number;
  onPlaybackRateChange: (rate: number) => void;
  /** The player portals its quality and prepare-clip controls here. */
  qualityRef: (node: HTMLElement | null) => void;
  /** The download button (it opens its own sheet), shown as a row. */
  download?: ReactNode;
  onFullscreen?: () => void;
  autoScroll: boolean;
  onAutoScrollChange: (on: boolean) => void;
}) {
  const { t } = useTranslation();
  const [view, setView] = useState<"menu" | "playback">("menu");
  // A speed chosen elsewhere (0.75×, 1.25× in the studio) still shows as picked.
  const rates = (REELS_RATES as readonly number[]).includes(playbackRate)
    ? REELS_RATES
    : [...REELS_RATES, playbackRate].sort((a, b) => a - b);
  const sheet = useRef<HTMLDivElement>(null);
  const backdrop = useRef<HTMLDivElement>(null);
  useModalOverlay(sheet, { layer: 70, extraRef: backdrop, onClose, returnFocus });
  const drag = useSheetDrag({ onClose });
  const row = (icon: ReactNode, label: string, onClick: () => void, extra?: ReactNode, disabled = false) => (
    <button type="button" className="reels-sheet-row" disabled={disabled} onClick={onClick}>
      <span className="reels-sheet-icon" aria-hidden="true">{icon}</span>
      <span className="reels-sheet-label">{label}</span>
      {extra}
    </button>
  );
  return createPortal(
    <div ref={backdrop} className="clip-share-backdrop reels-more-backdrop" onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div ref={sheet} {...drag} className="clip-share-sheet is-reels reels-more-sheet" role="dialog" aria-modal="true"
        aria-label={view === "menu" ? t("clipViewer.moreOptions") : t("clipViewer.playback")} tabIndex={-1}>
        <div className="clip-share-sheet-handle" aria-hidden="true" />
        <button type="button" className="reels-sheet-close" aria-label={t("common.close")} onClick={onClose}><X size={20} /></button>
        {view === "menu" ? (
          <>
            {feed && (
              <div className="reels-sheet-card">
                <button type="button" className="reels-sheet-row" disabled={feed.saving || feed.more} onClick={feed.onMore}>
                  <span className="reels-sheet-icon" aria-hidden="true"><ThumbsUp size={24} /></span>
                  <span className="reels-sheet-label">{t("forYou.more")}</span>
                  {feed.more ? <Check size={20} aria-hidden="true" /> : null}
                </button>
                {row(<EyeOff size={24} />, t("forYou.hide"), feed.onHide, null, feed.saving)}
              </div>
            )}
            <div className="reels-sheet-card">
              {row(<PlayCircle size={24} />, t("clipViewer.playback"), () => setView("playback"))}
              {download ? <div className="reels-sheet-row is-slot">{download}</div> : null}
            </div>
            <div className="reels-sheet-card">
              {row(<Info size={24} />, t("clipViewer.diveDetails"), onOpenDetails)}
              {onOpenEvaluation && row(<ClipboardCheck size={24} />, t("clipViewer.tabEvaluation"), onOpenEvaluation,
                evaluationPending ? <span className="reels-sheet-badge">{t("clipViewer.toRate")}</span> : null)}
            </div>
          </>
        ) : (
          <>
          <div className="reels-sheet-head">
            <button type="button" className="reels-sheet-back" aria-label={t("common.back")} onClick={() => setView("menu")}><ChevronLeft size={26} /></button>
            <h2>{t("clipViewer.playback")}</h2>
          </div>
          <div className="reels-sheet-card">
            {onFullscreen && row(<Maximize size={24} />, t("clipViewer.fullscreen"), onFullscreen)}
            <div className="reels-sheet-row is-static">
              <span className="reels-sheet-icon" aria-hidden="true"><Gauge size={24} /></span>
              <span className="reels-sheet-label">{t("clipViewer.speed")}</span>
              <span className="reels-segmented" role="group" aria-label={t("clipNav.playbackSpeed")}>
                {rates.map((rate) => (
                  <button key={rate} type="button" aria-pressed={rate === playbackRate} onClick={() => onPlaybackRateChange(rate)}>
                    {fmtRate(rate)}
                  </button>
                ))}
              </span>
            </div>
            <div className="reels-sheet-row is-static">
              <span className="reels-sheet-icon" aria-hidden="true"><MonitorPlay size={24} /></span>
              <span className="reels-sheet-label">{t("clipViewer.quality")}</span>
              <span ref={qualityRef} className="reels-quality-slot" />
            </div>
            <label className="reels-sheet-row is-static">
              <span className="reels-sheet-icon" aria-hidden="true"><RotateCw size={24} /></span>
              <span className="reels-sheet-label">{t("clipViewer.autoScroll")}</span>
              <input type="checkbox" role="switch" className="reels-switch" checked={autoScroll}
                onChange={(event) => onAutoScrollChange(event.target.checked)} />
            </label>
          </div>
          </>
        )}
      </div>
    </div>,
    document.body,
  );
}
