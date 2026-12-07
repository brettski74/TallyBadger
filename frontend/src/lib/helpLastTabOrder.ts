import type { KeyboardEvent } from "react";

/** Field help buttons: out of the natural tab order, reached after every other control. */
export const HELP_BUTTON_SELECTOR = ".field-help-button";

const CANDIDATES = "a[href], button, input, select, textarea, summary, [tabindex]";

function inClosedDetails(el: HTMLElement): boolean {
  for (let d = el.closest("details"); d; d = d.parentElement?.closest("details") ?? null) {
    const isOwnSummary = el.tagName === "SUMMARY" && el.parentElement === d;
    if (!d.open && !isOwnSummary) return true;
  }
  return false;
}

function reachable(el: HTMLElement): boolean {
  if ((el as HTMLButtonElement).disabled) return false;
  if (el instanceof HTMLInputElement && el.type === "hidden") return false;
  if (el.closest("[hidden], [inert]")) return false;
  return !inClosedDetails(el);
}

function controlsIn(root: ParentNode): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(CANDIDATES)].filter(
    (el) => reachable(el) && !el.matches(HELP_BUTTON_SELECTOR) && el.tabIndex >= 0,
  );
}

function helpButtonsIn(root: ParentNode): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(HELP_BUTTON_SELECTOR)].filter(reachable);
}

/**
 * A keydown handler for a form whose fields carry help buttons: Tab moves through the fields and
 * other controls in display order first, then through the help buttons.
 *
 * With `wrap`, Tab past the last help button returns to the first control, and Shift+Tab before
 * the first control goes to the last help button (for a modal dialog). Without it, Tab past the
 * last help button moves on to whatever follows the container.
 */
export function helpLastTabOrder({ wrap }: { wrap: boolean }) {
  return (e: KeyboardEvent<HTMLElement>) => {
    if (e.key !== "Tab" || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
    const container = e.currentTarget;
    const order = [...controlsIn(container), ...helpButtonsIn(container)];
    const current = order.indexOf(document.activeElement as HTMLElement);
    if (current < 0) return;
    let next = current + (e.shiftKey ? -1 : 1);
    if (next < 0 || next >= order.length) {
      if (wrap) {
        next = (next + order.length) % order.length;
      } else if (next < 0) {
        return; // The control before the first field is outside the container: the browser's own order.
      } else {
        const after = followingControl(container);
        if (!after) return;
        e.preventDefault();
        after.focus();
        return;
      }
    }
    e.preventDefault();
    order[next].focus();
  };
}

/** The first control after the container, within its dialog if it sits in one. */
function followingControl(container: HTMLElement): HTMLElement | undefined {
  const scope: ParentNode = container.closest("dialog") ?? document;
  return controlsIn(scope).find(
    (el) => !container.contains(el) && container.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING,
  );
}
