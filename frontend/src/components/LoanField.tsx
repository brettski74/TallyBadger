import { useId, type ReactNode } from "react";
import { Info } from "lucide-react";

interface LoanFieldProps {
  label: string;
  /** What the field is, and whether it is required, optional or for information only. */
  help: string;
  className?: string;
  children: (control: { id: string; "aria-describedby": string }) => ReactNode;
}

/**
 * A labelled Loan form field with its explanation: shown from a help icon beside the label on
 * hover or keyboard focus, and given to the control as its accessible description.
 */
export function LoanField({ label, help, className = "cheque-form-col", children }: LoanFieldProps) {
  const id = useId();
  const helpId = `${id}-help`;
  return (
    <div className={className}>
      <span className="loan-field-label">
        <label htmlFor={id}>{label}</label>
        <span className="field-help">
          <button type="button" className="field-help-button" aria-label={`About ${label}`} aria-describedby={helpId}>
            <Info size={14} strokeWidth={2} aria-hidden="true" />
          </button>
          <span role="tooltip" id={helpId} className="field-help-text">
            {help}
          </span>
        </span>
      </span>
      {children({ id, "aria-describedby": helpId })}
    </div>
  );
}
