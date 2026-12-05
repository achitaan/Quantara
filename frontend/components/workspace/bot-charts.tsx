"use client";
import {
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
} from "react";

/**
 * Charts for the Bot surface. They draw only what the caller passes in, which
 * is always read from a recorded paper account or a recorded `bot_eval`
 * report; nothing here computes a return, price or trade of its own beyond
 * re-expressing those recorded values (drawdown from the recorded equity
 * curve, shares of the recorded allocation).
 */

export type CurvePoint = { timestamp: string; equity: number; cash: number };
export type ChartEvent = {
  timestamp: string;
  kind: "fill" | "decision";
  label: string;
};

const usd = (value: number, compact = false) =>
  new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: compact ? 1 : 2,
    ...(compact ? { notation: "compact" as const } : {}),
  }).format(value);
const wholeUsd = (value: number) =>
  new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(value);
const signed = (value: number, digits = 2) =>
  (value > 0 ? "+" : value < 0 ? "−" : "") +
  Math.abs(value * 100).toFixed(digits) +
  "%";
const plainPercent = (value: number, digits = 2) =>
  (value * 100).toFixed(digits) + "%";
/** A threshold such as 0.05 shown as "-5%" (or "-7.5%"). */
const threshold = (value: number) => "-" + Number((value * 100).toFixed(2)) + "%";
const stamp = (raw: string) => {
  const date = new Date(raw);
  return Number.isNaN(date.getTime())
    ? raw
    : date.toISOString().slice(0, 16).replace("T", " ") + " UTC";
};
const day = (raw: string) => {
  const date = new Date(raw);
  return Number.isNaN(date.getTime()) ? raw : date.toISOString().slice(0, 10);
};

/** The rendered width of a wrapper, so SVG text stays at its real pixel size. */
function useMeasuredWidth(fallback: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const measure = () => {
      const next = Math.round(node.getBoundingClientRect().width);
      if (next > 0) setWidth(next);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** A two-or-more option switch announced as radio buttons. */
function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  function key(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const step =
      event.key === "ArrowRight" || event.key === "ArrowDown"
        ? 1
        : event.key === "ArrowLeft" || event.key === "ArrowUp"
          ? -1
          : 0;
    if (!step) return;
    event.preventDefault();
    const next = (index + step + options.length) % options.length;
    onChange(options[next].value);
    refs.current[next]?.focus();
  }
  return (
    <div className="bot-segment" role="radiogroup" aria-label={label}>
      {options.map((option, index) => (
        <button
          key={option.value}
          ref={(node) => {
            refs.current[index] = node;
          }}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          tabIndex={value === option.value ? 0 : -1}
          onClick={() => onChange(option.value)}
          onKeyDown={(event) => key(event, index)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/** Index of the last curve point at or before `time`, or -1. */
function locate(times: number[], time: number) {
  let low = 0,
    high = times.length - 1,
    found = -1;
  while (low <= high) {
    const mid = (low + high) >> 1;
    if (times[mid] <= time) {
      found = mid;
      low = mid + 1;
    } else high = mid - 1;
  }
  return found;
}

export function BotEquityChart({
  curve,
  events,
  start,
  dReduce,
  dHalt,
}: {
  curve: CurvePoint[];
  events: ChartEvent[];
  start: number | null;
  dReduce: number | null;
  dHalt: number | null;
}) {
  if (curve.length < 2)
    return (
      <p className="bot-callout">
        Step at least 2 bars to plot the equity and drawdown curves.
      </p>
    );
  return (
    <EquityPlot
      curve={curve}
      events={events}
      start={start}
      dReduce={dReduce}
      dHalt={dHalt}
    />
  );
}

function EquityPlot({
  curve,
  events,
  start,
  dReduce,
  dHalt,
}: {
  curve: CurvePoint[];
  events: ChartEvent[];
  start: number | null;
  dReduce: number | null;
  dHalt: number | null;
}) {
  const [mode, setMode] = useState<"value" | "drawdown">("value");
  const [showCash, setShowCash] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const [wrap, width] = useMeasuredWidth(760);
  const n = curve.length;
  const index = Math.min(selected ?? n - 1, n - 1);

  let peak = -Infinity;
  const drawdown = curve.map((p) => {
    peak = Math.max(peak, p.equity);
    return peak > 0 ? p.equity / peak - 1 : 0;
  });
  // Each recorded fill or risk decision sits on the bar it happened on.
  const times = curve.map((p) => Date.parse(p.timestamp));
  const last = times[n - 1];
  const byBar = new Map<number, ChartEvent[]>();
  for (const event of events) {
    const time = Date.parse(event.timestamp);
    if (!Number.isFinite(time) || time > last) continue;
    const at = locate(times, time);
    if (at < 0) continue;
    byBar.set(at, [...(byBar.get(at) ?? []), event]);
  }
  const base = start && start > 0 ? start : curve[0].equity;
  const policy = dReduce !== null && dHalt !== null;

  const compact = width < 520;
  const height = compact ? 220 : 260;
  const top = 16;
  const bottom = height - 30;
  let yMin: number, yMax: number;
  if (mode === "value") {
    const values = curve.flatMap((p) =>
      showCash ? [p.equity, p.cash] : [p.equity],
    );
    yMin = Math.min(...values);
    yMax = Math.max(...values);
    const pad = Math.max((yMax - yMin) * 0.08, Math.abs(yMax) * 0.002, 1);
    // Recorded values here are never negative, so the axis stops at $0.
    yMin = yMin >= 0 ? Math.max(0, yMin - pad) : yMin - pad;
    yMax += pad;
  } else {
    yMin = Math.min(...drawdown, policy ? -dHalt! * 1.15 : -0.01);
    yMax = 0;
    yMin -= Math.abs(yMin) * 0.04;
  }
  const axis = (v: number) =>
    mode === "value"
      ? compact || Math.abs(v) >= 1e6
        ? usd(v, true)
        : wholeUsd(v)
      : (v * 100).toFixed(1) + "%";
  const ticks = [yMin, (yMin + yMax) / 2, yMax];
  const left = Math.max(48, ...ticks.map((v) => axis(v).length * 6.6 + 14));
  const right = width - 12;
  const x = (i: number) => left + (i / (n - 1)) * (right - left);
  const y = (v: number) => bottom - ((v - yMin) / (yMax - yMin)) * (bottom - top);
  const stride = Math.max(1, Math.ceil(n / 700));
  const path = (values: number[]) =>
    values
      .map((v, i) => [i, v] as const)
      .filter(([i]) => i % stride === 0 || i === n - 1)
      .map(([i, v], k) => (k ? "L" : "M") + x(i).toFixed(1) + "," + y(v).toFixed(1))
      .join(" ");
  const series =
    mode === "value" ? curve.map((p) => p.equity) : drawdown;
  const point = curve[index];
  const here = byBar.get(index) ?? [];

  function pointer(event: PointerEvent<SVGSVGElement>) {
    const bounds = event.currentTarget.getBoundingClientRect();
    const scale = bounds.width / width;
    const ratio = (event.clientX - bounds.left - left * scale) / ((right - left) * scale);
    setSelected(Math.round(Math.max(0, Math.min(1, ratio)) * (n - 1)));
  }

  const deepest = Math.min(...drawdown);
  const label =
    mode === "value"
      ? `Equity${showCash ? " and cash" : ""} across ${n} recorded points, from ${usd(curve[0].equity)} to ${usd(curve[n - 1].equity)}`
      : `Drawdown from the running peak across ${n} recorded points, deepest ${plainPercent(deepest)}` +
        (policy
          ? `, with reduce at ${threshold(dReduce!)} and halt at ${threshold(dHalt!)}`
          : "");

  return (
    <div className="bot-chart">
      <div className="bot-chart-bar">
        <Segmented
          label="Chart view"
          value={mode}
          onChange={setMode}
          options={[
            { value: "value", label: "Portfolio value ($)" },
            { value: "drawdown", label: "Drawdown (%)" },
          ]}
        />
        {mode === "value" && (
          <label className="bot-check">
            <input
              type="checkbox"
              checked={showCash}
              onChange={(e) => setShowCash(e.target.checked)}
            />
            Show cash
          </label>
        )}
      </div>
      <div ref={wrap} className="bot-plot">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={label}
          onPointerMove={pointer}
          onPointerDown={pointer}
        >
          {ticks.map((v, i) => (
            <g key={i}>
              <line
                x1={left}
                x2={right}
                y1={y(v)}
                y2={y(v)}
                stroke="var(--line)"
                strokeDasharray="4 6"
              />
              <text
                x={left - 8}
                y={y(v) + 4}
                textAnchor="end"
                fill="var(--muted)"
                fontSize="11"
              >
                {axis(v)}
              </text>
            </g>
          ))}
          {mode === "drawdown" && (
            <path
              d={path(drawdown) + ` L${x(n - 1)},${y(0)} L${x(0)},${y(0)} Z`}
              fill="var(--accent)"
              fillOpacity="0.12"
              stroke="none"
            />
          )}
          {mode === "drawdown" &&
            policy &&
            (
              [
                ["Reduce", dReduce!, "var(--notice-text)"],
                ["Halt", dHalt!, "var(--error-text)"],
              ] as const
            ).map(([name, value, color]) => (
              <g key={name} className={"bot-threshold " + name.toLowerCase()}>
                <line
                  x1={left}
                  x2={right}
                  y1={y(-value)}
                  y2={y(-value)}
                  stroke={color}
                  strokeWidth="1.5"
                  strokeDasharray="7 5"
                />
                <text
                  x={right - 4}
                  y={y(-value) - 5}
                  textAnchor="end"
                  fill={color}
                  fontSize="12"
                  fontWeight="600"
                >
                  {name + " " + threshold(value)}
                </text>
              </g>
            ))}
          {mode === "value" && showCash && (
            <path
              d={path(curve.map((p) => p.cash))}
              fill="none"
              stroke="var(--muted)"
              strokeWidth="2"
              strokeDasharray="6 5"
            />
          )}
          <path
            d={path(series)}
            fill="none"
            stroke="var(--accent)"
            strokeWidth="2.5"
            strokeLinejoin="round"
          />
          {[...byBar.entries()].map(([i, list]) => {
            const decision = list.some((e) => e.kind === "decision");
            const fill = list.some((e) => e.kind === "fill");
            return (
              <g key={i}>
                {fill && (
                  <circle
                    cx={x(i)}
                    cy={y(series[i])}
                    r="3.5"
                    fill="var(--accent)"
                    stroke="var(--control)"
                    strokeWidth="1.5"
                  />
                )}
                {decision && (
                  <circle
                    cx={x(i)}
                    cy={y(series[i])}
                    r="6.5"
                    fill="none"
                    stroke="var(--coral)"
                    strokeWidth="2"
                  />
                )}
              </g>
            );
          })}
          <line
            x1={x(index)}
            x2={x(index)}
            y1={top}
            y2={bottom}
            stroke="var(--muted)"
            strokeDasharray="2 5"
          />
          <circle
            cx={x(index)}
            cy={y(series[index])}
            r="5"
            fill="var(--control)"
            stroke="var(--accent)"
            strokeWidth="2.5"
          />
          <text x={left} y={height - 9} fill="var(--muted)" fontSize="11">
            {day(curve[0].timestamp)}
          </text>
          <text
            x={right}
            y={height - 9}
            textAnchor="end"
            fill="var(--muted)"
            fontSize="11"
          >
            {day(curve[n - 1].timestamp)}
          </text>
        </svg>
      </div>
      <ul className="bot-legend" aria-label="Chart key">
        <li>
          <i className="key-line" aria-hidden="true" />
          {mode === "value" ? "Equity" : "Drawdown"}
        </li>
        {mode === "value" && showCash && (
          <li>
            <i className="key-dash" aria-hidden="true" />
            Cash
          </li>
        )}
        {mode === "drawdown" && policy && (
          <li>
            <i className="key-limit" aria-hidden="true" />
            Breaker limits
          </li>
        )}
        <li>
          <i className="key-dot" aria-hidden="true" />
          Trade
        </li>
        <li>
          <i className="key-ring" aria-hidden="true" />
          Risk decision
        </li>
      </ul>
      <label className="bot-scrub">
        <span>Inspect point</span>
        <input
          type="range"
          min={0}
          max={n - 1}
          value={index}
          aria-valuetext={stamp(point.timestamp)}
          onChange={(e) => setSelected(Number(e.target.value))}
        />
      </label>
      <div className="bot-readout">
        <p className="bot-readout-head">
          <strong>{stamp(point.timestamp)}</strong>
          <span>
            Point {index + 1} of {n}
          </span>
        </p>
        <dl>
          <div>
            <dt>Equity</dt>
            <dd>{usd(point.equity)}</dd>
          </div>
          <div>
            <dt>Cash</dt>
            <dd>{usd(point.cash)}</dd>
          </div>
          <div>
            <dt>Return vs start</dt>
            <dd>{signed(point.equity / base - 1)}</dd>
          </div>
          <div>
            <dt>Drawdown</dt>
            <dd>{plainPercent(drawdown[index])}</dd>
          </div>
        </dl>
        {here.length > 0 && (
          <ul className="bot-readout-events" aria-label="On this bar">
            {here.slice(0, 6).map((event, i) => (
              <li key={i} className={"event-" + event.kind}>
                {event.label}
              </li>
            ))}
            {here.length > 6 && <li>and {here.length - 6} more</li>}
          </ul>
        )}
      </div>
    </div>
  );
}

export type Slice = {
  symbol: string;
  shares: number;
  value: number | null;
  /** True when the value uses the last fill price because no mark was recorded. */
  estimated?: boolean;
};

const palette = ["var(--accent)", "#b7674b", "#4a8e9c", "#ba863d", "#7b6db0", "#5f8f4e"];
const shares = (value: number) =>
  new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(value);

export function AllocationBar({ slices, cash }: { slices: Slice[]; cash: number }) {
  const priced = slices.filter((s) => s.value !== null && s.value > 0);
  const total = priced.reduce((sum, s) => sum + s.value!, 0) + Math.max(cash, 0);
  if (total <= 0)
    return <p className="bot-callout">No allocation to show yet.</p>;
  const share = (value: number) => value / total;
  return (
    <div className="bot-alloc">
      <div className="bot-alloc-bar" role="img" aria-label="Current allocation">
        {priced.map((s, i) => (
          <span
            key={s.symbol}
            style={{
              width: (share(s.value!) * 100).toFixed(3) + "%",
              background: palette[i % palette.length],
            }}
          />
        ))}
        {cash > 0 && (
          <span
            className="cash"
            style={{ width: (share(cash) * 100).toFixed(3) + "%" }}
          />
        )}
      </div>
      <ul className="bot-alloc-legend" aria-label="Allocation detail">
        {slices.map((s) => {
          const i = priced.indexOf(s);
          return (
            <li key={s.symbol}>
              <i
                aria-hidden="true"
                style={{
                  background: i >= 0 ? palette[i % palette.length] : "var(--line)",
                }}
              />
              <strong>{s.symbol}</strong>
              <span>
                {s.value !== null && s.value > 0
                  ? plainPercent(share(s.value)) +
                    " · " +
                    shares(s.shares) +
                    " sh · " +
                    usd(s.value) +
                    (s.estimated ? " (last fill price)" : "")
                  : shares(s.shares) + " sh · price unavailable"}
              </span>
            </li>
          );
        })}
        <li>
          <i aria-hidden="true" className="cash" />
          <strong>Cash</strong>
          <span>{plainPercent(share(Math.max(cash, 0))) + " · " + usd(cash)}</span>
        </li>
      </ul>
    </div>
  );
}

export type BaselineRow = {
  key: string;
  name: string;
  sharpe: number | null;
  ci: [number, number] | null;
  totalReturn: number | null;
  maxDrawdown: number | null;
  target?: boolean;
  note?: string;
};

export function BaselineComparisonChart({ rows }: { rows: BaselineRow[] }) {
  const [wrap, width] = useMeasuredWidth(760);
  const compact = width < 520;
  const rowHeight = 34;
  const top = 8;
  const height = top + rows.length * rowHeight + 26;
  const labelWidth = compact ? 112 : 164;
  const valueWidth = 50;
  const left = labelWidth;
  const right = width - valueWidth - 8;
  const values = rows.flatMap((r) => [
    ...(r.sharpe === null ? [] : [r.sharpe]),
    ...(r.ci ?? []),
  ]);
  let lo = Math.min(0, ...values);
  let hi = Math.max(0, ...values);
  if (hi - lo < 1e-9) {
    lo = -1;
    hi = 1;
  }
  const pad = (hi - lo) * 0.06;
  lo -= lo < 0 ? pad : 0;
  hi += hi > 0 ? pad : 0;
  const x = (v: number) => left + ((v - lo) / (hi - lo)) * (right - left);
  const fixed = (v: number | null, digits = 2) =>
    v === null ? "n/a" : v.toFixed(digits);
  const target = rows.find((r) => r.target);
  return (
    <div className="bot-compare">
      <div ref={wrap} className="bot-plot">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={
            "Net Sharpe after costs for your strategy and " +
            (rows.length - 1) +
            " baselines" +
            (target?.sharpe !== null && target?.sharpe !== undefined
              ? "; your strategy " + target.sharpe.toFixed(2)
              : "")
          }
        >
          {rows.map((row, i) => {
            const mid = top + i * rowHeight + rowHeight / 2;
            const s = row.sharpe;
            return (
              <g key={row.key}>
                {row.target && (
                  <rect
                    x={0}
                    y={mid - rowHeight / 2 + 2}
                    width={width}
                    height={rowHeight - 4}
                    rx={10}
                    fill="var(--tint)"
                  />
                )}
                <text
                  x={8}
                  y={mid + 4}
                  fill={row.target ? "var(--accent)" : "var(--text)"}
                  fontSize="12"
                  fontWeight={row.target ? 700 : 500}
                >
                  {row.name}
                </text>
                {s !== null && (
                  <rect
                    x={Math.min(x(0), x(s))}
                    y={mid - 6}
                    width={Math.max(1.5, Math.abs(x(s) - x(0)))}
                    height={12}
                    rx={4}
                    fill={row.target ? "var(--accent)" : "var(--muted)"}
                    fillOpacity={row.target ? 1 : 0.55}
                  />
                )}
                {row.ci && (
                  <g stroke="var(--text)" strokeWidth="1.5">
                    <line x1={x(row.ci[0])} x2={x(row.ci[1])} y1={mid} y2={mid} />
                    <line x1={x(row.ci[0])} x2={x(row.ci[0])} y1={mid - 5} y2={mid + 5} />
                    <line x1={x(row.ci[1])} x2={x(row.ci[1])} y1={mid - 5} y2={mid + 5} />
                  </g>
                )}
                <text
                  x={width - 8}
                  y={mid + 4}
                  textAnchor="end"
                  fill="var(--text)"
                  fontSize="12"
                  fontWeight={row.target ? 700 : 500}
                >
                  {fixed(s)}
                </text>
              </g>
            );
          })}
          <line
            x1={x(0)}
            x2={x(0)}
            y1={top}
            y2={top + rows.length * rowHeight}
            stroke="var(--muted)"
            strokeWidth="1.5"
          />
          {[lo, 0, hi].map((v, i) => (
            <text
              key={i}
              x={x(v)}
              y={height - 8}
              textAnchor={i === 0 ? "start" : i === 2 ? "end" : "middle"}
              fill="var(--muted)"
              fontSize="11"
            >
              {v === 0 ? "0" : v.toFixed(2)}
            </text>
          ))}
        </svg>
      </div>
      <p className="bot-note">
        Bars show net Sharpe after simulated costs; whiskers mark the 95%
        interval where one was recorded.
      </p>
      <div
        className="bot-table"
        role="region"
        aria-label="Baseline figures"
        tabIndex={0}
      >
        <table>
          <thead>
            <tr>
              <th scope="col">Strategy</th>
              <th scope="col">Net Sharpe</th>
              <th scope="col">95% interval</th>
              <th scope="col">Total return</th>
              <th scope="col">Max drawdown</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key} className={row.target ? "target" : undefined}>
                <th scope="row">
                  {row.name}
                  {row.note && <span className="bot-row-note"> {row.note}</span>}
                </th>
                <td>{fixed(row.sharpe)}</td>
                <td>
                  {row.ci ? fixed(row.ci[0]) + " to " + fixed(row.ci[1]) : "n/a"}
                </td>
                <td>{row.totalReturn === null ? "n/a" : signed(row.totalReturn)}</td>
                <td>
                  {row.maxDrawdown === null ? "n/a" : plainPercent(row.maxDrawdown)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
