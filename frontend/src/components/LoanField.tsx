import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Info } from "lucide-react";

interface LoanFieldProps {
  label: string;
  /** What the field is, and whether it is required, optional or for information only. */
  help: string;
  className?: string;
  children: (control: { id: string; "aria-describedby": string }) => ReactNode;
}

const GAP = 6;
const MARGIN = 8;

/**
 * A labelled Loan form field with its explanation: shown from a help icon beside the label on
 * hover or keyboard focus, and given to the control as its accessible description.
 *
 * The help button is out of the natural tab order: the form puts it after its fields with
 * helpLastTabOrder.
 *
 * The explanation is fixed to the window at the icon's position rather than laid out inside the
 * form, so a dialog that scrolls its content can't clip it. It stays inside the window, opens
 * above the icon when there isn't room below, and closes on scroll, since it wouldn't follow.
 */
export function LoanField({ label, help, className = "cheque-form-col", children }: LoanFieldProps) {
  const id = useId();
  const helpId = `${id}-help`;
  const buttonRef = useRef<HTMLButtonElement>(null);
  const tipRef = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);

  const close = useCallback(() => {
    setOpen(false);
    setPosition(null);
  }, []);

  useLayoutEffect(() => {
    if (!open || !buttonRef.current || !tipRef.current) return;
    const anchor = buttonRef.current.getBoundingClientRect();
    const width = tipRef.current.offsetWidth;
    const height = tipRef.current.offsetHeight;
    const left = Math.max(MARGIN, Math.min(anchor.left, window.innerWidth - width - MARGIN));
    const below = anchor.bottom + GAP;
    const top = below + height > window.innerHeight - MARGIN ? Math.max(MARGIN, anchor.top - GAP - height) : below;
    setPosition({ top, left });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        // Close only the explanation, not the dialog it sits in.
        e.preventDefault();
        e.stopPropagation();
        close();
      }
    };
    document.addEventListener("scroll", close, true);
    document.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("scroll", close, true);
      document.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("resize", close);
    };
  }, [open, close]);

  return (
    <div className={className}>
      <span className="loan-field-label">
        <label htmlFor={id}>{label}</label>
        <span
          className="field-help"
          onMouseEnter={() => setOpen(true)}
          onMouseLeave={close}
          onFocus={() => setOpen(true)}
          onBlur={close}
        >
          <button
            ref={buttonRef}
            type="button"
            className="field-help-button"
            // Reached after the form's other controls: see helpLastTabOrder.
            tabIndex={-1}
            aria-label={`About ${label}`}
            aria-describedby={helpId}
          >
            <Info size={14} strokeWidth={2} aria-hidden="true" />
          </button>
          <span
            ref={tipRef}
            role="tooltip"
            id={helpId}
            className="field-help-text"
            hidden={!open}
            style={{
              position: "fixed",
              top: position ? `${position.top}px` : undefined,
              left: position ? `${position.left}px` : undefined,
              visibility: position ? undefined : "hidden",
            }}
          >
            {help}
          </span>
        </span>
      </span>
      {children({ id, "aria-describedby": helpId })}
    </div>
  );
}
