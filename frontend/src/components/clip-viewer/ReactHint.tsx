import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

const KEY = "dive-react-hint";
/** Shown in at most this many viewer sessions, never again once used. */
const MAX_SHOWS = 3;
const DELAY_MS = 1200;
const SHOW_MS = 6000;

function shows(): number {
  try { return Number(localStorage.getItem(KEY)) || 0; } catch { return MAX_SHOWS; }
}

/** The viewer found reactions (tray opened, or the tip tapped): no more tips. */
export function retireReactHint() {
  try { localStorage.setItem(KEY, String(MAX_SHOWS)); } catch { /* private mode */ }
}

/**
 * A one-line tip beside the react button: Instagram has no such button, so
 * nothing tells a Reels user where reactions live. A visual aid only; the
 * button keeps its own accessible name.
 */
export default function ReactHint({ active }: { active: boolean }) {
  const { t } = useTranslation();
  const [shown, setShown] = useState(false);
  const counted = useRef(false);
  useEffect(() => {
    if (!active || counted.current || shows() >= MAX_SHOWS) return;
    const delay = setTimeout(() => {
      counted.current = true;
      try { localStorage.setItem(KEY, String(shows() + 1)); } catch { /* private mode */ }
      setShown(true);
    }, DELAY_MS);
    return () => clearTimeout(delay);
  }, [active]);
  // Hidden by a sheet or the tray: it does not come back afterwards.
  useEffect(() => { if (!active) setShown(false); }, [active]);
  useEffect(() => {
    if (!shown) return;
    const hide = setTimeout(() => setShown(false), SHOW_MS);
    return () => clearTimeout(hide);
  }, [shown]);
  if (!shown || !active) return null;
  return (
    <button type="button" className="reels-react-hint" aria-hidden="true" tabIndex={-1}
      onClick={() => { retireReactHint(); setShown(false); }}>
      {t("reactions.hint")}
    </button>
  );
}
