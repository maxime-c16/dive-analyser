import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeft } from "lucide-react";
import type { PlayerTab } from "../../utils/playerTabs";
import "./clipViewer.css";

// Tablets and desktops: video, filmstrip and a permanent side panel. Phones
// (and phones in landscape) keep the immersive overlay player.
export const STUDIO_QUERY =
  "(min-width: 1024px), (min-width: 600px) and (min-height: 600px)";

const TABS: readonly PlayerTab[] = ["forYou", "mine"];

/**
 * "Pour vous / Mes plongeons". The bar slides to the tapped tab at once; the
 * other feed opens when the slide ends (the parent waits for `tabSlide`).
 */
export function PlayerFeedTabs({ active, onSelect }: { active: PlayerTab; onSelect: (tab: PlayerTab) => void }) {
  const { t } = useTranslation();
  const [shown, setShown] = useState(active);
  useEffect(() => setShown(active), [active]);
  const navRef = useRef<HTMLElement>(null);
  const [bar, setBar] = useState<{ x: number; w: number } | null>(null);
  useLayoutEffect(() => {
    const nav = navRef.current;
    if (!nav) return;
    const place = () => {
      const button = nav.querySelector<HTMLElement>(`[data-tab="${shown}"]`);
      if (!button) return;
      // Under the label, not the padded tap target.
      const style = getComputedStyle(button);
      const left = parseFloat(style.paddingLeft) || 0;
      const right = parseFloat(style.paddingRight) || 0;
      setBar({ x: button.offsetLeft + left, w: Math.max(0, button.offsetWidth - left - right) });
    };
    place();
    // Web fonts can widen the labels after the first paint.
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(place);
    observer?.observe(nav);
    return () => observer?.disconnect();
  }, [shown]);
  // The first placement does not slide in from the left edge.
  const [placed, setPlaced] = useState(false);
  useEffect(() => {
    if (!bar || placed) return;
    const frame = requestAnimationFrame(() => setPlaced(true));
    return () => cancelAnimationFrame(frame);
  }, [bar, placed]);

  return (
    <nav ref={navRef} className="clip-feed-tabs" aria-label={t("forYou.tabs")}>
      {TABS.map((tab) => (
        <button
          key={tab}
          type="button"
          data-tab={tab}
          aria-current={shown === tab ? "page" : undefined}
          onClick={() => {
            if (shown === tab) return;
            setShown(tab);
            onSelect(tab);
          }}
        >
          {t(tab === "forYou" ? "forYou.title" : "forYou.mine")}
        </button>
      ))}
      {bar && (
        <span
          className={`clip-feed-tabs-bar${placed ? " is-placed" : ""}`}
          aria-hidden="true"
          style={{ width: bar.w, transform: `translateX(${bar.x}px)` }}
        />
      )}
    </nav>
  );
}

/**
 * The player's frame while the other feed loads: same header and tabs as the
 * open player, over black, so switching tabs never flashes the library.
 */
export function PlayerShell({
  active,
  onSelect,
  onClose,
  message,
  backLabel,
}: {
  active: PlayerTab;
  onSelect: (tab: PlayerTab) => void;
  onClose: () => void;
  message?: string;
  /** "Back" when closing returns to the page that opened the player rather than the Library. */
  backLabel?: string;
}) {
  const { t } = useTranslation();
  const [studio] = useState(() => window.matchMedia?.(STUDIO_QUERY).matches ?? true);
  return (
    <div className="fixed inset-0 z-50 overscroll-none bg-black" role="presentation">
      <section className={`clip-viewer is-shell ${studio ? "is-studio" : "is-reels"}`} aria-busy="true" aria-label={t(active === "forYou" ? "forYou.title" : "forYou.mine")}>
        <header className="clip-header">
          <button type="button" onClick={onClose} aria-label={backLabel ?? t("notFound.backToLibrary")} className="clip-back">
            <ArrowLeft size={20} />
            <span>{backLabel ?? t("nav.dives")}</span>
          </button>
          <div className="clip-header-end">
            <PlayerFeedTabs active={active} onSelect={onSelect} />
          </div>
        </header>
        <div className="clip-loading" role="status">
          <span className="clip-loading-ring" aria-hidden="true" />
          <p>{message ?? t("videoPlayer.loadingVideo")}</p>
        </div>
      </section>
    </div>
  );
}
