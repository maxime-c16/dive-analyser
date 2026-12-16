import { useRef, type PointerEvent } from "react";

const GRAB_PX = 64;

interface SheetDragOptions {
  /** Drag down from the top edge (or a fast flick) closes the sheet. */
  onClose: () => void;
  /** Sheets that can grow: drag up opens full height, down returns. */
  expanded?: boolean;
  onExpandedChange?: (expanded: boolean) => void;
  /** Resting heights, in % of the container, while the finger drags up. */
  heights?: { rest: number; expanded: number };
}

/** Instagram sheets follow the finger from their top edge (handle and
 * header): down closes, up opens full height where the sheet allows it. */
export function useSheetDrag({ onClose, expanded = false, onExpandedChange, heights }: SheetDragOptions) {
  const drag = useRef<{ id: number; y: number; t: number; dy: number; live: boolean } | null>(null);
  const reset = (sheet: HTMLElement) => {
    sheet.classList.remove("is-dragging");
    sheet.style.transform = "";
    sheet.style.height = "";
  };
  return {
    onPointerDown: (event: PointerEvent<HTMLElement>) => {
      if (event.button > 0) return;
      const rect = event.currentTarget.getBoundingClientRect();
      // Above the sheet (its small video's sound button) or below the grab zone.
      if (event.clientY < rect.top || event.clientY - rect.top > GRAB_PX) return;
      drag.current = { id: event.pointerId, y: event.clientY, t: performance.now(), dy: 0, live: false };
    },
    onPointerMove: (event: PointerEvent<HTMLElement>) => {
      const current = drag.current;
      if (!current || current.id !== event.pointerId) return;
      current.dy = event.clientY - current.y;
      if (!current.live && Math.abs(current.dy) < 6) return;
      const sheet = event.currentTarget;
      if (!current.live) {
        current.live = true;
        try { sheet.setPointerCapture(event.pointerId); } catch { /* synthetic pointer */ }
        sheet.classList.add("is-dragging");
        window.getSelection?.()?.removeAllRanges();
      }
      sheet.style.transform = current.dy > 0 ? `translateY(${current.dy}px)` : "";
      sheet.style.height = current.dy < 0 && heights
        ? `calc(${expanded ? heights.expanded : heights.rest}% + ${-current.dy}px)`
        : "";
    },
    onPointerUp: (event: PointerEvent<HTMLElement>) => {
      const current = drag.current;
      drag.current = null;
      if (!current?.live) return;
      reset(event.currentTarget);
      const velocity = current.dy / Math.max(1, performance.now() - current.t);
      if (current.dy > 90 || velocity > 0.6) {
        if (expanded && onExpandedChange) onExpandedChange(false);
        else onClose();
      } else if (current.dy < -50 && onExpandedChange) onExpandedChange(true);
    },
    onPointerCancel: (event: PointerEvent<HTMLElement>) => {
      drag.current = null;
      reset(event.currentTarget);
    },
  };
}
