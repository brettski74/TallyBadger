/**
 * Ctrl/Cmd+Shift+N — new entity on list views.
 * Uses Shift+N (not plain N) because browsers reserve Ctrl/Cmd+N for a new window.
 * Matches `code` so Linux/Firefox control-character `key` values still match.
 */
export function isNewChord(e: KeyboardEvent): boolean {
  const keyMatch = e.key === "n" || e.key === "N";
  const codeMatch = e.code === "KeyN";
  return (keyMatch || codeMatch) && (e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey;
}

interface ChordEvent {
  key: string;
  code?: string;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
}

/** Ctrl/Cmd+S — save (STYLE "Keyboard Shortcuts"). */
export function isSaveChord(e: ChordEvent): boolean {
  const keyMatch = e.key === "s" || e.key === "S" || e.code === "KeyS";
  return keyMatch && (e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey;
}

/** Ctrl/Cmd+Shift+D — discard staged changes (STYLE "Keyboard Shortcuts"). */
export function isDiscardChord(e: ChordEvent): boolean {
  const keyMatch = e.key === "d" || e.key === "D" || e.code === "KeyD";
  return keyMatch && (e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey;
}

/**
 * A `keydown` handler for a form or modal dialog: Ctrl/Cmd+S submits the form (the element itself
 * or the first form inside it), Ctrl/Cmd+Shift+D calls `discard`. Attach it as `onKeyDown` so it
 * applies while focus is anywhere inside the element.
 */
export function formChordKeyDown(discard?: () => void) {
  return (e: ChordEvent & { currentTarget: Element; preventDefault: () => void }) => {
    if (isSaveChord(e)) {
      e.preventDefault();
      const el = e.currentTarget;
      const form = el instanceof HTMLFormElement ? el : el.querySelector("form");
      form?.requestSubmit();
    } else if (discard && isDiscardChord(e)) {
      e.preventDefault();
      discard();
    }
  };
}
