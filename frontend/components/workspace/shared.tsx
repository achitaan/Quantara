import type { ReactNode } from "react";
import type { Json } from "@/lib/client";
import { label } from "@/lib/format";

export function ThemeSwitch({
  theme,
  onChange,
  disabled = false,
}: {
  theme: "light" | "dark";
  onChange: () => void;
  disabled?: boolean;
}) {
  const next = theme === "light" ? "dark" : "light";
  return (
    <button
      className="theme-toggle"
      type="button"
      onClick={onChange}
      disabled={disabled}
      aria-label={"Switch to " + next + " mode"}
      title={"Switch to " + next + " mode"}
    >
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        aria-hidden
      >
        {next === "dark" ? (
          <path d="M20.6 13.2A8.8 8.8 0 0 1 10.8 3.4a8.8 8.8 0 1 0 9.8 9.8Z" />
        ) : (
          <>
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4 19 5" />
          </>
        )}
      </svg>
      <span className="theme-label">{label(next)} mode</span>
    </button>
  );
}
export function Icon({ name }: { name: "Simulator" | "Models" }) {
  const path =
    name === "Simulator"
      ? "M4 3l17 9L4 21z"
      : "M12 3l9 5v8l-9 5-9-5V8z M3 8l9 5 9-5 M12 13v8";
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <path d={path} />
    </svg>
  );
}
export function Field({
  name,
  title,
  value,
  options,
  type = "text",
  min,
  max,
  step,
  required = true,
}: {
  name: string;
  title: string;
  value?: string | number;
  options?: (string | { value: string; label: string })[];
  type?: string;
  min?: number;
  max?: number;
  step?: number | string;
  required?: boolean;
}) {
  return (
    <label className="field">
      <span>{title}</span>
      {options ? (
        <select name={name} defaultValue={value} required={required}>
          {options.map((o) => {
            const v = typeof o === "string" ? o : o.value;
            return (
              <option key={v} value={v}>
                {typeof o === "string" ? label(o) : o.label}
              </option>
            );
          })}
        </select>
      ) : (
        <input
          name={name}
          type={type}
          defaultValue={value}
          min={min}
          max={max}
          step={step}
          required={required}
        />
      )}
    </label>
  );
}
export function ExecutionCosts() {
  return (
    <>
      <Field
        name="commission"
        title="Commission per fill"
        type="number"
        min={0}
        step={0.01}
        value={0}
      />
      <Field
        name="slippage"
        title="Slippage (basis points)"
        type="number"
        min={0}
        max={1000}
        step={0.1}
        value={5}
      />
      <Field
        name="spread"
        title="Bid/ask spread (basis points)"
        type="number"
        min={0}
        max={1000}
        step={0.1}
        value={0}
      />
      <Field
        name="participation"
        title="Maximum share of bar volume"
        type="number"
        min={0.000001}
        max={1}
        step="any"
        value={0.01}
      />
      <Field name="benchmark" title="Benchmark symbol" value="SPY" />
    </>
  );
}
export function Panel({
  title,
  subtitle,
  children,
  className = "",
}: {
  title?: string;
  subtitle?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={"panel " + className}>
      {(title || subtitle) && (
        <div className="panel-heading">
          {title && <h3>{title}</h3>}
          {subtitle && <p>{subtitle}</p>}
        </div>
      )}
      {children}
    </section>
  );
}
export function Table({
  data,
  keys,
}: {
  data: Record<string, Json>[];
  keys: string[];
}) {
  if (!data.length) return <p className="empty">No records yet.</p>;
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            {keys.map((k) => (
              <th key={k}>{label(k)}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.slice(-100).map((row, i) => (
            <tr key={i}>
              {keys.map((k) => (
                <td key={k}>
                  {typeof row[k] === "number"
                    ? (row[k] as number).toLocaleString("en", {
                        maximumFractionDigits: 4,
                      })
                    : typeof row[k] === "object"
                      ? JSON.stringify(row[k])
                      : String(row[k] ?? "—")}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {data.length > 100 && (
        <small>
          Showing the most recent 100 records. Download the complete log for all
          trades.
        </small>
      )}
    </div>
  );
}
