import clsx from "clsx";
import { useEffect, useRef } from "preact/hooks";
import { Icon, type IconName } from "./icons";

interface TextFieldProps {
  id: string;
  label: string;
  value: string;
  onInput: (v: string) => void;
  error?: string | null;
  supporting?: string;
  leading?: IconName;
  type?: "text" | "url" | "password";
  inputMode?: "url" | "text" | "numeric" | "decimal";
  /** a unit shown after the value, like "seconds" */
  suffix?: string;
  placeholder?: string;
  autoFocus?: boolean;
  autoComplete?: string;
  required?: boolean;
}

export function TextField({
  id,
  label,
  value,
  onInput,
  error,
  supporting,
  leading,
  type = "text",
  inputMode,
  suffix,
  placeholder,
  autoFocus,
  autoComplete,
  required,
}: TextFieldProps) {
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (autoFocus) input.current?.focus();
  }, [autoFocus]);
  const note = error ?? supporting;
  return (
    <div class={clsx("field", error && "invalid")}>
      <div class="field-box">
        {leading && <Icon name={leading} class="field-icon" />}
        <input
          ref={input}
          id={id}
          type={type as "text"} // Preact types `type` as a union of per-type attribute sets
          inputMode={inputMode}
          value={value}
          placeholder={placeholder ?? " "}
          autoComplete={autoComplete}
          required={required}
          aria-invalid={error ? true : undefined}
          aria-describedby={note ? `${id}-note` : undefined}
          onInput={(e) => onInput(e.currentTarget.value)}
        />
        <label for={id}>{label}</label>
        {suffix && (
          <span class="field-suffix md-body-medium" aria-hidden="true">
            {suffix}
          </span>
        )}
        {error && <Icon name="error" class="field-error-icon" />}
      </div>
      {note && (
        <p id={`${id}-note`} class="field-note md-body-small" role={error ? "alert" : undefined}>
          {note}
        </p>
      )}
    </div>
  );
}
