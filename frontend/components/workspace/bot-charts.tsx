"use client";
import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
} from "react";

/**
 * Charts for the Bot surface. They draw only what the caller passes in, which
 * is always read from a recorded paper account, its saved market history or a
 * recorded `bot_eval` report; nothing here computes a return, price or trade
 * of its own beyond re-expressing those recorded values (drawdown from the
 * recorded equity curve, exposure from recorded equity and cash, summed
 * recorded fill costs, the benchmark's recorded closes rescaled to the bot's
 * equity, shares of the recorded allocation).
 */

export type CurvePoint = { timestamp: string; equity: number; cash: number };
/** One recorded fill, with its recorded commission plus slippage cost. */
export type ChartFill = {
  timestamp: string;
  symbol: string;
  side: "buy" | "sell";
  quantity: number;
  price: number;
  cost: number;
};
/** One recorded risk-gate decision (`state.decisions`). */
export type ChartDecision = {
  timestamp: string;
  action: string;
  from: string;
  to: string;
  label: string;
  /** The breaker high-water mark recorded with the decision, when there is one. */
  breakerHwm?: number;
  /** The bar a manual reset was applied on, when the record has it. */
  barTimestamp?: string;
};
/** One saved market bar (`GET /api/market/{id}`). */
export type MarketBar = {
  timestamp: string;
  symbol: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

type Regime = "normal" | "reduce" | "halt";
const regimeNames: Record<Regime, string> = {
  normal: "Normal",
  reduce: "Reduced",
  halt: "Halted",
};
const isRegime = (value: string): value is Regime =>
  value === "normal" || value === "reduce" || value === "halt";
/** Decisions drawn as a risk marker on the chart. */
const RISK_ACTIONS = new Set([
  "transition",
  "flatten",
  "cancel_buys",
  "gate_modified",
  "gate_skip",
  "stale_block",
  "reset_breaker",
]);
/** `risk_gate.MAX_DECISIONS`: older decisions are dropped beyond this. */
const DECISION_CAP = 100;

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
const plainPercent = (value: number, digits = 2) => {
  const p = value * 100;
  // A rounding residue such as -1e-14 reads as 0.00%, never "-0.00%".
  return (Math.abs(p) < 0.5 * 10 ** -digits ? 0 : p).toFixed(digits) + "%";
};
const amount = (value: number) =>
  new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(value);
const volumeText = (value: number) =>
  new Intl.NumberFormat("en-US", {
    notation: value >= 1e5 ? "compact" : "standard",
    maximumFractionDigits: 1,
  }).format(value);
/** A threshold such as 0.05 shown as "-5%" (or "-7.5%"). */
const threshold = (value: number) => "-" + Number((value * 100).toFixed(2)) + "%";
const stamp = (raw: string) => {
  const date = new Date(raw);
  return Number.isNaN(date.getTime())
    ? raw
    : date.toISOString().slice(0, 16).replace("T", " ") + " UTC";
};
const day = (time: number) =>
  Number.isFinite(time) ? new Date(time).toISOString().slice(0, 10) : "";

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

function Check({
  label,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="bot-check">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      {label}
    </label>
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

/** An SVG path through the points; a `null` lifts the pen. */
function pathOf(points: ([number, number] | null)[]) {
  let d = "";
  let pen = false;
  for (const p of points) {
    if (!p) {
      pen = false;
      continue;
    }
    d += (pen ? "L" : "M") + p[0].toFixed(1) + "," + p[1].toFixed(1) + " ";
    pen = true;
  }
  return d.trim();
}

/** Closed areas from each unbroken run of points down to `base`. */
function areaOf(points: ([number, number] | null)[], base: number) {
  const out: string[] = [];
  let run: [number, number][] = [];
  const flush = () => {
    if (run.length)
      out.push(
        "M" +
          run.map((p) => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" L") +
          ` L${run.at(-1)![0].toFixed(1)},${base.toFixed(1)} L${run[0][0].toFixed(1)},${base.toFixed(1)} Z`,
      );
    run = [];
  };
  for (const p of points) {
    if (p) run.push(p);
    else flush();
  }
  flush();
  return out.join(" ");
}

/**
 * The bar each recorded decision belongs to, in recorded order, or -1.
 * Gate decisions carry their bar's timestamp. An explicit breaker reset is
 * stamped with wall-clock time instead, which in replay is later than every
 * historical bar, so it is placed from the record around it: no earlier than
 * the bar of the decision recorded before it, before the bar of the next one,
 * at least two bars before the first buy fill that follows (a buy is gated on
 * one bar and fills on the next), and on the latest such bar whose recorded
 * equity is the breaker peak the reset rebased to.
 */
function placeDecisions(
  decisions: ChartDecision[],
  times: number[],
  equity: number[],
  buyBars: number[],
) {
  const n = times.length;
  const last = times[n - 1];
  const RESET = -2;
  // Only bar-stamped gate decisions bound where a reset can sit.
  const gate = (d: ChartDecision) =>
    RISK_ACTIONS.has(d.action) && d.action !== "reset_breaker";
  const out = decisions.map((d) => {
    if (d.action === "reset_breaker") {
      // A reset recorded with its bar's timestamp sits on that exact bar.
      const exact = d.barTimestamp ? Date.parse(d.barTimestamp) : NaN;
      if (Number.isFinite(exact) && exact <= last) {
        const at = locate(times, exact);
        if (at >= 0) return at;
      }
      return RESET;
    }
    const time = Date.parse(d.timestamp);
    return Number.isFinite(time) && time <= last ? locate(times, time) : -1;
  });
  for (let k = 0; k < decisions.length; k++) {
    if (out[k] !== RESET) continue;
    const d = decisions[k];
    let lo = 0;
    for (let j = k - 1; j >= 0; j--)
      if (out[j] >= 0 && gate(decisions[j])) {
        lo = out[j];
        break;
      }
    let hi = n - 1;
    for (let j = k + 1; j < decisions.length; j++)
      if (out[j] >= 0 && gate(decisions[j])) {
        hi = Math.min(hi, out[j] - 1);
        break;
      }
    const time = Date.parse(d.timestamp);
    if (Number.isFinite(time)) {
      const at = locate(times, time);
      if (at < 0) {
        out[k] = -1;
        continue;
      }
      hi = Math.min(hi, at);
    }
    const buy = buyBars.find((b) => b > lo);
    if (buy !== undefined) hi = Math.min(hi, buy - 2);
    hi = Math.max(hi, lo);
    let at = hi;
    const target = d.breakerHwm;
    if (typeof target === "number" && Number.isFinite(target))
      for (let i = hi; i >= lo; i--)
        if (Math.abs(equity[i] - target) <= 1e-6 * Math.max(1, Math.abs(target))) {
          at = i;
          break;
        }
    out[k] = at;
  }
  return out;
}

const up = (cx: number, cy: number, s = 6) =>
  `M${cx},${cy - s} L${cx + s},${cy + s * 0.8} L${cx - s},${cy + s * 0.8} Z`;
const down = (cx: number, cy: number, s = 6) =>
  `M${cx},${cy + s} L${cx + s},${cy - s * 0.8} L${cx - s},${cy - s * 0.8} Z`;
const diamond = (cx: number, cy: number, s = 5.5) =>
  `M${cx},${cy - s} L${cx + s},${cy} L${cx},${cy + s} L${cx - s},${cy} Z`;
const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

/** Evenly spaced date ticks along the visible window. */
function dateTicks(times: number[], w0: number, compact: boolean) {
  const visible = times.slice(w0);
  const intraday = visible.some((t, i) => i > 0 && day(t) === day(visible[i - 1]));
  const years =
    new Set(visible.map((t) => new Date(t).getUTCFullYear())).size > 1;
  const format = (t: number) => {
    if (!Number.isFinite(t)) return "";
    const d = new Date(t);
    const md = d.toLocaleDateString("en-US", {
      month: "short",
      day: "numeric",
      timeZone: "UTC",
    });
    if (intraday) return md + " " + d.toISOString().slice(11, 16);
    return years ? md + " '" + String(d.getUTCFullYear()).slice(2) : md;
  };
  const m = visible.length;
  const count = Math.min(m, compact ? (intraday ? 3 : 4) : 6);
  const out: { index: number; text: string }[] = [];
  for (let k = 0; k < count; k++) {
    const index = w0 + Math.round((k * (m - 1)) / Math.max(1, count - 1));
    if (!out.some((t) => t.index === index))
      out.push({ index, text: format(times[index]) });
  }
  return out;
}

/** Everything the panels share, read once from the recorded account. */
type Model = {
  curve: CurvePoint[];
  times: number[];
  n: number;
  base: number;
  hwm: number[];
  /** Drawdown from the lifetime peak. */
  drawdown: number[];
  /** Drawdown from the breaker's peak (the lifetime one when there is no gate). */
  breakerDrawdown: (number | null)[];
  gated: boolean;
  exposure: number[];
  barReturn: (number | null)[];
  cumCost: number[];
  regime: (Regime | null)[];
  fillsByBar: Map<number, ChartFill[]>;
  decisionsByBar: Map<number, ChartDecision[]>;
};

export type BotChartProps = {
  curve: CurvePoint[];
  fills: ChartFill[];
  decisions: ChartDecision[];
  /** The breaker state recorded now (`state.risk.breaker_state`), when a gate is set. */
  breakerNow: string | null;
  start: number | null;
  dReduce: number | null;
  dHalt: number | null;
  grossCap: number | null;
  reduceScale: number | null;
  holdings: Record<string, number>;
  /** The saved market history's bars, or null while loading or unavailable. */
  bars: MarketBar[] | null;
  benchmarkSymbol: string;
  tradedSymbols: string[];
};

export function BotEquityChart(props: BotChartProps) {
  if (props.curve.length < 2)
    return (
      <p className="bot-callout">
        Step at least 2 bars to plot the equity, drawdown and exposure panels.
      </p>
    );
  return <DetailedChart {...props} />;
}

const PORTFOLIO = "__portfolio";
type WindowSize = "all" | "60" | "20";

function DetailedChart(props: BotChartProps) {
  const { curve, fills, decisions, bars, tradedSymbols, breakerNow } = props;
  const [scope, setScope] = useState(PORTFOLIO);
  const [windowSize, setWindowSize] = useState<WindowSize>("all");
  const [selected, setSelected] = useState<number | null>(null);

  // Saved bars by symbol and exact timestamp.
  const priceIndex = useMemo(() => {
    if (!bars) return null;
    const out = new Map<string, Map<number, MarketBar>>();
    for (const bar of bars) {
      const time = Date.parse(bar.timestamp);
      if (!Number.isFinite(time)) continue;
      let series = out.get(bar.symbol);
      if (!series) out.set(bar.symbol, (series = new Map()));
      series.set(time, bar);
    }
    return out;
  }, [bars]);

  const n = curve.length;
  const times = curve.map((p) => Date.parse(p.timestamp));
  const last = times[n - 1];
  const base = props.start && props.start > 0 ? props.start : curve[0].equity;
  const equity = curve.map((p) => p.equity);

  // The lifetime running peak (the reporting high-water mark).
  let peak = -Infinity;
  const hwm = curve.map((p) => (peak = Math.max(peak, p.equity)));
  const drawdown = curve.map((p, i) => (hwm[i] > 0 ? p.equity / hwm[i] - 1 : 0));
  const exposure = curve.map((p) =>
    p.equity > 0 ? clamp((p.equity - p.cash) / p.equity, 0, 1) : 0,
  );
  const barReturn = curve.map((p, i) =>
    i > 0 && curve[i - 1].equity > 0 ? p.equity / curve[i - 1].equity - 1 : null,
  );

  // Each recorded fill or decision sits on the bar it happened on.
  const fillsByBar = new Map<number, ChartFill[]>();
  const costByBar = new Map<number, number>();
  for (const fill of fills) {
    const time = Date.parse(fill.timestamp);
    if (!Number.isFinite(time) || time > last) continue;
    const at = locate(times, time);
    if (at < 0) continue;
    fillsByBar.set(at, [...(fillsByBar.get(at) ?? []), fill]);
    costByBar.set(at, (costByBar.get(at) ?? 0) + fill.cost);
  }
  let running = 0;
  const cumCost = curve.map((_, i) => (running += costByBar.get(i) ?? 0));
  const buyBars = [...fillsByBar.entries()]
    .filter(([, list]) => list.some((f) => f.side === "buy"))
    .map(([i]) => i)
    .sort((a, b) => a - b);
  const placed = placeDecisions(decisions, times, equity, buyBars);
  const decisionsByBar = new Map<number, ChartDecision[]>();
  decisions.forEach((decision, k) => {
    const at = placed[k];
    if (at >= 0) decisionsByBar.set(at, [...(decisionsByBar.get(at) ?? []), decision]);
  });
  // Decisions in the order they took effect: by bar, then as recorded.
  const ordered = decisions
    .map((d, k) => ({ d, k, bar: placed[k] }))
    .filter((e) => e.bar >= 0)
    .sort((a, b) => a.bar - b.bar || a.k - b.k);
  // When older decisions were trimmed, bars before the oldest kept one are unknown.
  const capped = decisions.length >= DECISION_CAP;
  const knownFrom = capped ? (ordered[0]?.bar ?? n) : 0;

  // The breaker regime on each bar, replayed from the recorded transitions.
  const changes = ordered.filter((e) => isRegime(e.d.to) && isRegime(e.d.from));
  const regime: (Regime | null)[] = [];
  if (breakerNow !== null) {
    let current: Regime = changes.length
      ? (changes[0].d.from as Regime)
      : isRegime(breakerNow)
        ? breakerNow
        : "normal";
    let k = 0;
    for (let i = 0; i < n; i++) {
      while (k < changes.length && changes[k].bar <= i) current = changes[k++].d.to as Regime;
      regime.push(i < knownFrom ? null : current);
    }
  } else for (let i = 0; i < n; i++) regime.push(null);

  // The breaker's own peak, which a breaker reset (or a replay cooldown from
  // halt) rebases to the recorded `breaker_hwm`; every recorded `breaker_hwm`
  // pins it to the server's value on that bar. Its drawdown is the one the
  // Reduce and Halt limits apply to (`risk.drawdown`).
  const anchors = ordered.filter(
    (e) => typeof e.d.breakerHwm === "number" && Number.isFinite(e.d.breakerHwm) && e.d.breakerHwm > 0,
  );
  const firstAnchor = anchors[0]?.bar ?? n;
  const breakerDrawdown: (number | null)[] = [];
  let breakerPeak = -Infinity;
  for (let i = 0, a = 0; i < n; i++) {
    breakerPeak = Math.max(breakerPeak, equity[i]);
    while (a < anchors.length && anchors[a].bar <= i) breakerPeak = anchors[a++].d.breakerHwm!;
    breakerDrawdown.push(
      breakerNow === null
        ? drawdown[i]
        : capped && i < firstAnchor
          ? null
          : breakerPeak > 0
            ? Math.min(0, equity[i] / breakerPeak - 1)
            : 0,
    );
  }

  const model: Model = {
    curve,
    times,
    n,
    base,
    hwm,
    drawdown,
    breakerDrawdown,
    gated: breakerNow !== null,
    exposure,
    barReturn,
    cumCost,
    regime,
    fillsByBar,
    decisionsByBar,
  };

  const symbols = [...new Set(tradedSymbols)].filter((s) => priceIndex?.has(s));
  const active = scope !== PORTFOLIO && symbols.includes(scope) ? scope : PORTFOLIO;

  const sizes: WindowSize[] = ["all", ...(n > 60 ? (["60"] as const) : []), "20"];
  const size = sizes.includes(windowSize) ? windowSize : "all";
  const w0 = size === "all" ? 0 : Math.max(0, n - Number(size));
  const index = clamp(selected ?? n - 1, w0, n - 1);
  const windowControl =
    n > 20 ? (
      <Segmented
        label="Chart window"
        value={size}
        onChange={setWindowSize}
        options={sizes.map((s) => ({
          value: s,
          label: s === "all" ? "All" : "Last " + s,
        }))}
      />
    ) : null;

  const scopeOptions = [
    { value: PORTFOLIO, label: "Portfolio" },
    ...symbols.map((s) => ({ value: s, label: s })),
  ];

  return (
    <div className="bot-chart">
      {symbols.length > 0 &&
        (symbols.length <= 6 ? (
          <Segmented
            label="Chart scope"
            value={active}
            onChange={setScope}
            options={scopeOptions}
          />
        ) : (
          <label className="bot-select">
            <span>Chart scope</span>
            <select value={active} onChange={(e) => setScope(e.target.value)}>
              {scopeOptions.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </label>
        ))}
      {active === PORTFOLIO ? (
        <PortfolioPanels
          model={model}
          props={props}
          priceIndex={priceIndex}
          w0={w0}
          index={index}
          onIndex={setSelected}
          windowControl={windowControl}
        />
      ) : (
        <SymbolPanels
          key={active}
          model={model}
          symbol={active}
          series={priceIndex!.get(active)!}
          fills={fills.filter((f) => f.symbol === active)}
          held={(props.holdings[active] ?? 0) > 1e-9}
          w0={w0}
          index={index}
          onIndex={setSelected}
          windowControl={windowControl}
        />
      )}
    </div>
  );
}

/** Pointer position on the plot to a curve index inside the window. */
function pickIndex(
  event: PointerEvent<SVGSVGElement>,
  width: number,
  left: number,
  right: number,
  w0: number,
  n: number,
) {
  const bounds = event.currentTarget.getBoundingClientRect();
  const scale = bounds.width / width;
  const ratio = (event.clientX - bounds.left - left * scale) / ((right - left) * scale);
  return w0 + Math.round(clamp(ratio, 0, 1) * (n - 1 - w0));
}

function Scrubber({
  w0,
  n,
  index,
  times,
  onIndex,
}: {
  w0: number;
  n: number;
  index: number;
  times: number[];
  onIndex: (index: number) => void;
}) {
  return (
    <label className="bot-scrub">
      <span>Inspect bar</span>
      <input
        type="range"
        min={w0}
        max={n - 1}
        value={index}
        aria-label="Inspect bar on chart"
        aria-valuetext={stamp(new Date(times[index]).toISOString())}
        onChange={(e) => onIndex(Number(e.target.value))}
      />
    </label>
  );
}

function fillLine(fill: ChartFill) {
  return (
    (fill.side === "sell" ? "Sold " : "Bought ") +
    amount(fill.quantity) +
    " " +
    fill.symbol +
    " @ " +
    usd(fill.price) +
    " · cost " +
    usd(fill.cost)
  );
}

type Lower = "exposure" | "returns" | "costs";
const lowerNames: Record<Lower, string> = {
  exposure: "Exposure (% invested)",
  returns: "Bar return (%)",
  costs: "Cumulative costs ($)",
};

function PortfolioPanels({
  model,
  props,
  priceIndex,
  w0,
  index,
  onIndex,
  windowControl,
}: {
  model: Model;
  props: BotChartProps;
  priceIndex: Map<string, Map<number, MarketBar>> | null;
  w0: number;
  index: number;
  onIndex: (index: number) => void;
  windowControl: ReactNode;
}) {
  const { curve, times, n, base, hwm, drawdown, exposure, barReturn, cumCost, regime } =
    model;
  const { dReduce, dHalt, grossCap, reduceScale, benchmarkSymbol } = props;
  const [scale, setScale] = useState<"usd" | "pct">("usd");
  const [benchOn, setBenchOn] = useState(true);
  const [peakOn, setPeakOn] = useState(true);
  const [cashOn, setCashOn] = useState(false);
  const [marksOn, setMarksOn] = useState(true);
  const [lower, setLower] = useState<Lower>("exposure");
  const [wrap, width] = useMeasuredWidth(760);
  const gradient = "bot-eq-" + useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const m = n - w0;
  const policy = dReduce !== null && dHalt !== null;
  const equity = curve.map((p) => p.equity);

  // The benchmark's recorded close on each bar, rescaled to the bot's equity
  // on the first bar of the window that has one.
  const benchSeries = priceIndex?.get(benchmarkSymbol);
  const benchClose = times.map((t) => benchSeries?.get(t)?.close ?? null);
  const anchor = benchClose.findIndex((c, i) => i >= w0 && c !== null && c > 0);
  const bench = benchClose.map((c, i) =>
    i >= w0 && anchor >= 0 && c !== null ? (equity[anchor] * c) / benchClose[anchor]! : null,
  );
  const benchAvailable = bench.filter((v) => v !== null).length >= 2;
  const benchShown = benchAvailable && benchOn;
  const cashShown = cashOn && scale === "usd";

  const v = (value: number) => (scale === "usd" ? value : value / base - 1);
  const main = equity.map(v);

  const compact = width < 520;
  const h = compact ? { p1: 205, p2: 95, p3: 85 } : { p1: 250, p2: 115, p3: 100 };
  const gap = 30;
  const p1Top = 14;
  const p1Bot = p1Top + h.p1;
  const p2Top = p1Bot + gap;
  const p2Bot = p2Top + h.p2;
  const p3Top = p2Bot + gap;
  const p3Bot = p3Top + h.p3;
  const height = p3Bot + 30;

  // Panel 1 bounds from the visible window only.
  const inView: number[] = [];
  for (let i = w0; i < n; i++) {
    inView.push(main[i]);
    if (peakOn) inView.push(v(hwm[i]));
    if (benchShown && bench[i] !== null) inView.push(v(bench[i]!));
    if (cashShown) inView.push(curve[i].cash);
  }
  let y1Min = Math.min(...inView);
  let y1Max = Math.max(...inView);
  const pad1 =
    scale === "usd"
      ? Math.max((y1Max - y1Min) * 0.08, Math.abs(y1Max) * 0.002, 1)
      : Math.max((y1Max - y1Min) * 0.08, 0.0005);
  y1Min = scale === "usd" && y1Min >= 0 ? Math.max(0, y1Min - pad1) : y1Min - pad1;
  y1Max += pad1;
  const ticks1 = [0, 1, 2, 3, 4].map((k) => y1Min + ((y1Max - y1Min) * k) / 4);
  const spread1 = y1Max - y1Min;
  const axis1 = (value: number) =>
    scale === "usd"
      ? compact || Math.abs(value) >= 1e6
        ? usd(value, true)
        : wholeUsd(value)
      : signed(value, spread1 < 0.02 ? 2 : 1);

  // Panel 2: drawdown from the breaker's peak (the lifetime one without a gate).
  const dd = model.breakerDrawdown;
  let trough = -1;
  for (let i = w0; i < n; i++)
    if (dd[i] !== null && (trough < 0 || dd[i]! < dd[trough]!)) trough = i;
  const deepest = trough >= 0 ? dd[trough]! : 0;
  const ddFloor = Math.min(deepest, policy ? -dHalt! * 1.15 : -0.01) * 1.04;
  const ticks2 = [0, ddFloor / 2, ddFloor];
  const axis2 = (value: number) => (value === 0 ? "0%" : (value * 100).toFixed(1) + "%");
  const ddName = model.gated ? "Breaker drawdown from peak" : "Drawdown from peak";

  // Panel 3: the chosen lower series.
  const retView = barReturn.slice(w0).filter((r): r is number => r !== null);
  const retMax = Math.max(0.0005, ...retView.map(Math.abs)) * 1.1;
  const costMax = Math.max(1, cumCost[n - 1]) * 1.08;
  const lo3 = lower === "exposure" ? 0 : lower === "returns" ? -retMax : 0;
  const hi3 =
    lower === "exposure"
      ? Math.max(1, grossCap ?? 1)
      : lower === "returns"
        ? retMax
        : costMax;
  const ticks3 = [lo3, (lo3 + hi3) / 2, hi3];
  const axis3 = (value: number) =>
    lower === "exposure"
      ? Math.round(value * 100) + "%"
      : lower === "returns"
        ? value === 0
          ? "0%"
          : signed(value, 2)
        : value >= 1000
          ? usd(value, true)
          : usd(value);

  const labels = [...ticks1.map(axis1), ...ticks2.map(axis2), ...ticks3.map(axis3)];
  const left = Math.max(52, ...labels.map((t) => t.length * 6.8 + 14));
  const right = width - 12;
  const step = (right - left) / Math.max(1, m - 1);
  const x = (i: number) => left + (i - w0) * step;
  const y1 = (value: number) => p1Bot - ((value - y1Min) / (y1Max - y1Min)) * (p1Bot - p1Top);
  const y2 = (value: number) => p2Top + (value / ddFloor) * (p2Bot - p2Top);
  const y3 = (value: number) => p3Bot - ((value - lo3) / (hi3 - lo3)) * (p3Bot - p3Top);

  const stride = Math.max(1, Math.ceil(m / 700));
  const sample: number[] = [];
  for (let i = w0; i < n; i++) if ((i - w0) % stride === 0 || i === n - 1) sample.push(i);
  const line = (values: (number | null)[], y: (value: number) => number) =>
    pathOf(sample.map((i) => (values[i] === null ? null : [x(i), y(values[i]!)])));
  const area = (values: (number | null)[], y: (value: number) => number, floor: number) =>
    areaOf(
      sample.map((i) => (values[i] === null ? null : [x(i), y(values[i]!)])),
      floor,
    );

  // Risk-regime spans inside the window.
  const spans: { from: number; to: number; regime: Regime }[] = [];
  for (let i = w0; i < n; i++) {
    const r = regime[i];
    if (r !== "reduce" && r !== "halt") continue;
    const prev = spans.at(-1);
    if (prev && prev.regime === r && prev.to === i - 1) prev.to = i;
    else spans.push({ from: i, to: i, regime: r });
  }
  const band = (top: number, bottom: number) =>
    spans.map((s) => {
      const a = clamp(x(s.from) - step / 2, left, right);
      const b = clamp(x(s.to) + step / 2, left, right);
      return (
        <rect
          key={top + "-" + s.from}
          className={"bot-band " + s.regime}
          x={a}
          y={top}
          width={Math.max(2, b - a)}
          height={bottom - top}
          fill={s.regime === "halt" ? "var(--coral)" : "var(--notice-text)"}
          fillOpacity={s.regime === "halt" ? 0.14 : 0.1}
        />
      );
    });

  // The exposure cap on each bar: gross cap, scaled down while reduced.
  const capAt = regime.map((r) =>
    grossCap === null || r === null || r === "halt"
      ? null
      : grossCap * (r === "reduce" ? (reduceScale ?? 1) : 1),
  );
  let capEnd = -1;
  for (let i = n - 1; i >= w0 && capEnd < 0; i--) if (capAt[i] !== null) capEnd = i;
  const lastCap = capEnd >= 0 ? capAt[capEnd]! : null;

  const idx = index;
  const point = curve[idx];
  const benchmarkName = benchmarkSymbol + " (same start)";
  const here = model.fillsByBar.get(idx) ?? [];
  const happened = model.decisionsByBar.get(idx) ?? [];
  const lowerValue =
    lower === "exposure" ? exposure[idx] : lower === "returns" ? barReturn[idx] : cumCost[idx];
  const benchReturn =
    anchor >= 0 && bench[n - 1] !== null ? bench[n - 1]! / equity[anchor] - 1 : null;

  const what =
    scale === "usd" ? "Equity" + (cashShown ? " and cash" : "") : "Return vs start";
  const ariaLabel =
    `${what} across ${m} recorded points, from ${scale === "usd" ? usd(equity[w0]) : signed(main[w0])} to ${scale === "usd" ? usd(equity[n - 1]) : signed(main[n - 1])}` +
    (benchShown
      ? `, with benchmark ${benchmarkSymbol} rescaled to the bot's equity at the window start`
      : "") +
    `; ${ddName.toLowerCase()}, deepest ${plainPercent(deepest)}` +
    (policy ? `, with reduce at ${threshold(dReduce!)} and halt at ${threshold(dHalt!)}` : "") +
    `; lower panel ${lowerNames[lower]}`;

  const xTicks = dateTicks(times, w0, compact);
  const regimeText = (r: Regime | null) =>
    props.breakerNow === null ? "No risk gate" : r === null ? "Not recorded" : regimeNames[r];

  return (
    <>
      <div className="bot-chart-tools">
        <div className="bot-chart-bar">
          <Segmented
            label="Chart scale"
            value={scale}
            onChange={setScale}
            options={[
              { value: "usd", label: "Dollars ($)" },
              { value: "pct", label: "Return (%)" },
            ]}
          />
          {windowControl}
        </div>
        <div className="bot-chart-bar">
          <div className="bot-overlays" role="group" aria-label="Show on chart">
            {benchAvailable && (
              <Check label="Benchmark" checked={benchOn} onChange={setBenchOn} />
            )}
            <Check label="Peak (HWM)" checked={peakOn} onChange={setPeakOn} />
            <Check
              label="Cash"
              checked={cashOn}
              disabled={scale !== "usd"}
              onChange={setCashOn}
            />
            <Check label="Markers" checked={marksOn} onChange={setMarksOn} />
          </div>
          <Segmented
            label="Lower panel"
            value={lower}
            onChange={setLower}
            options={[
              { value: "exposure", label: "Exposure %" },
              { value: "returns", label: "Bar return %" },
              { value: "costs", label: "Costs ($)" },
            ]}
          />
        </div>
      </div>
      <p className="bot-note bot-chart-summary">
        {m} bars · {day(times[w0])} to {day(times[n - 1])} · Period return{" "}
        {signed(equity[n - 1] / equity[w0] - 1)} · Deepest{" "}{model.gated ? "breaker drawdown" : "drawdown"} in view{" "}
        {plainPercent(deepest)}
        {benchShown && benchReturn !== null
          ? ` · ${benchmarkSymbol} ${signed(benchReturn)}`
          : ""}
      </p>
      <div ref={wrap} className="bot-plot">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={ariaLabel}
          onPointerMove={(e) => onIndex(pickIndex(e, width, left, right, w0, n))}
          onPointerDown={(e) => onIndex(pickIndex(e, width, left, right, w0, n))}
        >
          <defs>
            <linearGradient id={gradient} x1="0" x2="0" y1="0" y2="1">
              <stop offset="0%" stopColor="var(--accent)" stopOpacity="0.22" />
              <stop offset="100%" stopColor="var(--accent)" stopOpacity="0" />
            </linearGradient>
          </defs>
          {band(p1Top, p1Bot)}
          {band(p2Top, p2Bot)}
          {band(p3Top, p3Bot)}

          {/* Panel 1: equity or return */}
          {ticks1.map((value, i) => (
            <g key={"g1" + i}>
              <line
                x1={left}
                x2={right}
                y1={y1(value)}
                y2={y1(value)}
                stroke="var(--line)"
                strokeDasharray={i === 0 ? undefined : "4 6"}
              />
              <text
                x={left - 8}
                y={y1(value) + 4}
                textAnchor="end"
                fill="var(--muted)"
                fontSize="12"
              >
                {axis1(value)}
              </text>
            </g>
          ))}
          {(() => {
            const baseline = scale === "usd" ? base : 0;
            return baseline > y1Min && baseline < y1Max ? (
              <line
                className="bot-baseline"
                x1={left}
                x2={right}
                y1={y1(baseline)}
                y2={y1(baseline)}
                stroke="var(--muted)"
                strokeOpacity="0.55"
                strokeWidth="1"
              />
            ) : null;
          })()}
          <path
            d={area(main, y1, p1Bot)}
            fill={`url(#${gradient})`}
            stroke="none"
          />
          {peakOn && (
            <path
              d={line(hwm.map(v), y1)}
              fill="none"
              stroke="var(--muted)"
              strokeWidth="1.5"
              strokeDasharray="3 4"
            />
          )}
          {benchShown && (
            <path
              className="bot-bench-line"
              d={line(bench.map((b) => (b === null ? null : v(b))), y1)}
              fill="none"
              stroke="var(--bot-bench)"
              strokeWidth="2"
              strokeDasharray="6 4"
            />
          )}
          {cashShown && (
            <path
              d={line(
                curve.map((p) => p.cash),
                y1,
              )}
              fill="none"
              stroke="var(--text)"
              strokeOpacity="0.55"
              strokeWidth="1.75"
              strokeDasharray="2 3 8 3"
            />
          )}
          <path
            d={line(main, y1)}
            fill="none"
            stroke="var(--accent)"
            strokeWidth="2.5"
            strokeLinejoin="round"
          />
          {marksOn &&
            [...model.fillsByBar.entries()]
              .filter(([i]) => i >= w0)
              .map(([i, list]) => {
                const cy = y1(main[i]);
                return (
                  <g key={"f" + i}>
                    {list.some((f) => f.side === "buy") && (
                      <path
                        className="bot-mark-buy"
                        d={up(x(i), clamp(cy + 13, p1Top + 6, p1Bot - 6))}
                        fill="var(--green)"
                        stroke="var(--control)"
                        strokeWidth="1.5"
                      />
                    )}
                    {list.some((f) => f.side === "sell") && (
                      <path
                        className="bot-mark-sell"
                        d={down(x(i), clamp(cy - 13, p1Top + 6, p1Bot - 6))}
                        fill="var(--coral)"
                        stroke="var(--control)"
                        strokeWidth="1.5"
                      />
                    )}
                  </g>
                );
              })}
          {marksOn &&
            [...model.decisionsByBar.entries()]
              .filter(([i, list]) => i >= w0 && list.some((d) => RISK_ACTIONS.has(d.action)))
              .map(([i]) => (
                <path
                  key={"d" + i}
                  className="bot-mark-risk"
                  d={diamond(x(i), p1Top + 7)}
                  fill="var(--notice-text)"
                  stroke="var(--control)"
                  strokeWidth="1.5"
                />
              ))}

          {/* Panel 2: drawdown from peak and the breaker limits */}
          <text x={left} y={p2Top - 10} fill="var(--text)" fontSize="12" fontWeight="600">
            {ddName}
          </text>
          {ticks2.map((value, i) => (
            <g key={"g2" + i}>
              <line
                x1={left}
                x2={right}
                y1={y2(value)}
                y2={y2(value)}
                stroke="var(--line)"
                strokeDasharray={i === 0 ? undefined : "4 6"}
              />
              <text
                x={left - 8}
                y={y2(value) + 4}
                textAnchor="end"
                fill="var(--muted)"
                fontSize="12"
              >
                {axis2(value)}
              </text>
            </g>
          ))}
          <path
            d={area(dd, y2, y2(0))}
            fill="var(--coral)"
            fillOpacity="0.2"
            stroke="none"
          />
          <path d={line(dd, y2)} fill="none" stroke="var(--coral)" strokeWidth="1.75" />
          {policy &&
            (
              [
                ["Reduce", dReduce!, "var(--notice-text)", -5],
                ["Halt", dHalt!, "var(--error-text)", 15],
              ] as const
            ).map(([name, value, color, dy]) => (
              <g key={name} className={"bot-threshold " + name.toLowerCase()}>
                <line
                  x1={left}
                  x2={right}
                  y1={y2(-value)}
                  y2={y2(-value)}
                  stroke={color}
                  strokeWidth="1.5"
                  strokeDasharray="7 5"
                />
                <text
                  x={right - 4}
                  y={y2(-value) + dy}
                  textAnchor="end"
                  fill={color}
                  fontSize="12"
                  fontWeight="600"
                >
                  {name + " " + threshold(value)}
                </text>
              </g>
            ))}
          {deepest < 0 && (
            <g className="bot-trough">
              <circle
                cx={x(trough)}
                cy={y2(deepest)}
                r="4.5"
                fill="var(--coral)"
                stroke="var(--control)"
                strokeWidth="1.5"
              />
              <text
                x={x(trough) + (x(trough) > (left + right) / 2 ? -9 : 9)}
                y={clamp(y2(deepest) - 8, p2Top + 12, p2Bot - 2)}
                textAnchor={x(trough) > (left + right) / 2 ? "end" : "start"}
                fill="var(--error-text)"
                fontSize="12"
                fontWeight="600"
              >
                {"Max " + plainPercent(deepest)}
              </text>
            </g>
          )}

          {/* Panel 3: exposure, bar returns or cumulative costs */}
          <text x={left} y={p3Top - 10} fill="var(--text)" fontSize="12" fontWeight="600">
            {lowerNames[lower]}
          </text>
          {ticks3.map((value, i) => (
            <g key={"g3" + i}>
              <line
                x1={left}
                x2={right}
                y1={y3(value)}
                y2={y3(value)}
                stroke="var(--line)"
                strokeDasharray={value === 0 ? undefined : "4 6"}
              />
              <text
                x={left - 8}
                y={y3(value) + 4}
                textAnchor="end"
                fill="var(--muted)"
                fontSize="12"
              >
                {axis3(value)}
              </text>
            </g>
          ))}
          {lower === "exposure" && (
            <>
              <path
                d={area(exposure, y3, y3(0))}
                fill="var(--accent)"
                fillOpacity="0.2"
                stroke="none"
              />
              <path d={line(exposure, y3)} fill="none" stroke="var(--accent)" strokeWidth="1.75" />
              {lastCap !== null && (
                <g className="bot-cap">
                  <path
                    d={line(capAt, y3)}
                    fill="none"
                    stroke="var(--notice-text)"
                    strokeWidth="1.5"
                    strokeDasharray="7 5"
                  />
                  <text
                    x={x(capEnd) - left > 90 ? x(capEnd) - 4 : x(capEnd) + 4}
                    y={y3(lastCap) + (lastCap > 0.85 ? 15 : -5)}
                    textAnchor={x(capEnd) - left > 90 ? "end" : "start"}
                    fill="var(--notice-text)"
                    fontSize="12"
                    fontWeight="600"
                  >
                    {"Cap " + Math.round(lastCap * 100) + "%"}
                  </text>
                </g>
              )}
            </>
          )}
          {lower === "returns" &&
            sample.map((i) => {
              const r = barReturn[i];
              if (r === null) return null;
              const w = clamp(step * stride * 0.7, 1.5, 14);
              const a = y3(Math.max(r, 0));
              const b = y3(Math.min(r, 0));
              return (
                <rect
                  key={"r" + i}
                  x={x(i) - w / 2}
                  y={a}
                  width={w}
                  height={Math.max(1, b - a)}
                  rx={Math.min(2, w / 3)}
                  fill={r >= 0 ? "var(--green)" : "var(--coral)"}
                />
              );
            })}
          {lower === "costs" && (
            <>
              <path
                d={
                  "M" +
                  x(w0) +
                  "," +
                  y3(cumCost[w0]) +
                  sample
                    .slice(1)
                    .map((i) => ` H${x(i).toFixed(1)} V${y3(cumCost[i]).toFixed(1)}`)
                    .join("") +
                  ` L${x(n - 1)},${y3(0)} L${x(w0)},${y3(0)} Z`
                }
                fill="var(--notice-text)"
                fillOpacity="0.14"
                stroke="none"
              />
              <path
                d={
                  "M" +
                  x(w0) +
                  "," +
                  y3(cumCost[w0]) +
                  sample
                    .slice(1)
                    .map((i) => ` H${x(i).toFixed(1)} V${y3(cumCost[i]).toFixed(1)}`)
                    .join("")
                }
                fill="none"
                stroke="var(--notice-text)"
                strokeWidth="1.75"
              />
            </>
          )}

          {/* One crosshair across all three panels */}
          <line
            x1={x(idx)}
            x2={x(idx)}
            y1={p1Top}
            y2={p3Bot}
            stroke="var(--muted)"
            strokeDasharray="2 5"
          />
          <line
            x1={left}
            x2={right}
            y1={y1(main[idx])}
            y2={y1(main[idx])}
            stroke="var(--muted)"
            strokeOpacity="0.7"
            strokeDasharray="1 4"
          />
          {peakOn && (
            <circle cx={x(idx)} cy={y1(v(hwm[idx]))} r="3.5" fill="var(--muted)" />
          )}
          {benchShown && bench[idx] !== null && (
            <circle
              cx={x(idx)}
              cy={y1(v(bench[idx]!))}
              r="4"
              fill="var(--control)"
              stroke="var(--bot-bench)"
              strokeWidth="2"
            />
          )}
          {cashShown && (
            <circle cx={x(idx)} cy={y1(point.cash)} r="3.5" fill="var(--text)" fillOpacity="0.6" />
          )}
          <circle
            cx={x(idx)}
            cy={y1(main[idx])}
            r="5"
            fill="var(--control)"
            stroke="var(--accent)"
            strokeWidth="2.5"
          />
          {dd[idx] !== null && (
            <circle
              cx={x(idx)}
              cy={y2(dd[idx]!)}
              r="4"
              fill="var(--control)"
              stroke="var(--coral)"
              strokeWidth="2"
            />
          )}
          {lowerValue !== null && (
            <circle
              cx={x(idx)}
              cy={y3(lowerValue)}
              r="4"
              fill="var(--control)"
              stroke={lower === "costs" ? "var(--notice-text)" : "var(--accent)"}
              strokeWidth="2"
            />
          )}
          {xTicks.map((tick, k) => (
            <text
              key={tick.index}
              x={x(tick.index)}
              y={height - 9}
              textAnchor={k === 0 ? "start" : k === xTicks.length - 1 ? "end" : "middle"}
              fill="var(--muted)"
              fontSize="12"
            >
              {tick.text}
            </text>
          ))}
        </svg>
      </div>
      <ul className="bot-legend" aria-label="Chart key">
        <li>
          <i className="key-line" aria-hidden="true" />
          {scale === "usd" ? "Bot equity" : "Bot return"}
        </li>
        {peakOn && (
          <li>
            <i className="key-peak" aria-hidden="true" />
            Peak (HWM)
          </li>
        )}
        {benchShown && (
          <li>
            <i className="key-bench" aria-hidden="true" />
            {benchmarkName}
          </li>
        )}
        {cashShown && (
          <li>
            <i className="key-dash" aria-hidden="true" />
            Cash
          </li>
        )}
        {marksOn && (
          <>
            <li>
              <span className="key-glyph buy" aria-hidden="true">
                ▲
              </span>
              Buy
            </li>
            <li>
              <span className="key-glyph sell" aria-hidden="true">
                ▼
              </span>
              Sell
            </li>
            <li>
              <span className="key-glyph risk" aria-hidden="true">
                ◆
              </span>
              Risk event
            </li>
          </>
        )}
        {policy && (
          <li>
            <i className="key-band" aria-hidden="true" />
            Reduce / Halt band
          </li>
        )}
      </ul>
      <Scrubber w0={w0} n={n} index={idx} times={times} onIndex={onIndex} />
      <div className="bot-readout">
        <p className="bot-readout-head">
          <strong>{stamp(point.timestamp)}</strong>
          <span>
            Bar {idx + 1} of {n}
          </span>
        </p>
        <dl>
          <div>
            <dt>Equity</dt>
            <dd>{usd(point.equity)}</dd>
          </div>
          <div>
            <dt>Return vs start</dt>
            <dd>{signed(point.equity / base - 1)}</dd>
          </div>
          {benchAvailable && (
            <>
              <div>
                <dt>{benchmarkName}</dt>
                <dd>{bench[idx] === null ? "No bar" : usd(bench[idx]!)}</dd>
              </div>
              <div>
                <dt>Spread vs {benchmarkSymbol}</dt>
                <dd>
                  {bench[idx] === null || anchor < 0
                    ? "—"
                    : signed(
                        point.equity / equity[anchor] - bench[idx]! / equity[anchor],
                      )}
                </dd>
              </div>
            </>
          )}
          {model.gated ? (
            <>
              <div>
                <dt>Breaker drawdown</dt>
                <dd>{dd[idx] === null ? "Not recorded" : plainPercent(dd[idx]!)}</dd>
              </div>
              {(dd[idx] === null || Math.abs(dd[idx]! - drawdown[idx]) > 1e-9) && (
                <div>
                  <dt>Lifetime drawdown</dt>
                  <dd>{plainPercent(drawdown[idx])}</dd>
                </div>
              )}
            </>
          ) : (
            <div>
              <dt>Drawdown</dt>
              <dd>{plainPercent(drawdown[idx])}</dd>
            </div>
          )}
          <div>
            <dt>Invested / Cash</dt>
            <dd>
              {plainPercent(exposure[idx], 0)} invested · {usd(point.cash)} cash
            </dd>
          </div>
          <div>
            <dt>Bar change</dt>
            <dd>{barReturn[idx] === null ? "—" : signed(barReturn[idx]!)}</dd>
          </div>
          <div>
            <dt>Cum. costs</dt>
            <dd>{usd(cumCost[idx])}</dd>
          </div>
          <div>
            <dt>Regime</dt>
            <dd>{regimeText(regime[idx])}</dd>
          </div>
        </dl>
        <ul className="bot-readout-events" aria-label="On this bar">
          {here.length === 0 && happened.length === 0 && (
            <li className="event-none">No trades or risk interventions on this bar</li>
          )}
          {here.slice(0, 8).map((fill, i) => (
            <li key={"f" + i} className={"event-" + fill.side}>
              {fillLine(fill)}
            </li>
          ))}
          {here.length > 8 && <li>and {here.length - 8} more fills</li>}
          {happened.slice(0, 6).map((d, i) => (
            <li key={"d" + i} className="event-decision">
              {d.label}
            </li>
          ))}
          {happened.length > 6 && <li>and {happened.length - 6} more decisions</li>}
        </ul>
      </div>
    </>
  );
}

function SymbolPanels({
  model,
  symbol,
  series,
  fills,
  held,
  w0,
  index,
  onIndex,
  windowControl,
}: {
  model: Model;
  symbol: string;
  series: Map<number, MarketBar>;
  fills: ChartFill[];
  held: boolean;
  w0: number;
  index: number;
  onIndex: (index: number) => void;
  windowControl: ReactNode;
}) {
  const { times, n } = model;
  const [wrap, width] = useMeasuredWidth(760);
  const m = n - w0;
  const barAt = times.map((t) => series.get(t) ?? null);
  const close = barAt.map((b) => (b ? b.close : null));

  // Fills of this symbol on each bar, at their recorded execution prices.
  const byBar = new Map<number, ChartFill[]>();
  for (const [i, list] of model.fillsByBar) {
    const own = list.filter((f) => f.symbol === symbol);
    if (own.length) byBar.set(i, own);
  }
  // Average cost of the shares still held, replayed from the recorded fills.
  let shares = 0,
    cost = 0;
  for (const fill of fills) {
    if (fill.side === "buy") {
      shares += fill.quantity;
      cost += fill.quantity * fill.price;
    } else if (shares > 0) {
      const sold = Math.min(fill.quantity, shares);
      cost -= (cost / shares) * sold;
      shares -= sold;
    }
  }
  const avgEntry = held && shares > 1e-9 ? cost / shares : null;

  const compact = width < 520;
  const p1Top = 14;
  const p1Bot = p1Top + (compact ? 195 : 230);
  const p2Top = p1Bot + 30;
  const p2Bot = p2Top + (compact ? 75 : 85);
  const height = p2Bot + 30;

  const inView: number[] = [];
  let volMax = 0;
  for (let i = w0; i < n; i++) {
    if (close[i] !== null) inView.push(close[i]!);
    for (const f of byBar.get(i) ?? []) inView.push(f.price);
    volMax = Math.max(volMax, barAt[i]?.volume ?? 0);
  }
  if (avgEntry !== null) inView.push(avgEntry);
  if (!inView.length) inView.push(0, 1);
  let lo = Math.min(...inView);
  let hi = Math.max(...inView);
  const pad = Math.max((hi - lo) * 0.08, Math.abs(hi) * 0.002, 0.01);
  lo = Math.max(0, lo - pad);
  hi += pad;
  volMax = Math.max(1, volMax) * 1.08;
  const ticks1 = [0, 1, 2, 3, 4].map((k) => lo + ((hi - lo) * k) / 4);
  const ticks2 = [0, volMax / 2, volMax];
  const axis1 = (value: number) => usd(value, value >= 10000);
  const labels = [...ticks1.map(axis1), ...ticks2.map(volumeText)];
  const left = Math.max(52, ...labels.map((t) => t.length * 6.8 + 14));
  const right = width - 12;
  const step = (right - left) / Math.max(1, m - 1);
  const x = (i: number) => left + (i - w0) * step;
  const y1 = (value: number) => p1Bot - ((value - lo) / (hi - lo)) * (p1Bot - p1Top);
  const y2 = (value: number) => p2Bot - (value / volMax) * (p2Bot - p2Top);
  const stride = Math.max(1, Math.ceil(m / 700));
  const sample: number[] = [];
  for (let i = w0; i < n; i++) if ((i - w0) % stride === 0 || i === n - 1) sample.push(i);

  const visibleFills = [...byBar.entries()].filter(([i]) => i >= w0);
  const buys = visibleFills.reduce((s, [, l]) => s + l.filter((f) => f.side === "buy").length, 0);
  const sells = visibleFills.reduce((s, [, l]) => s + l.filter((f) => f.side === "sell").length, 0);
  const pricedBars = close.slice(w0).filter((c) => c !== null).length;
  const ariaLabel = `${symbol} close price across ${pricedBars} bars, with ${buys} buy and ${sells} sell fills at recorded prices${avgEntry !== null ? ", average entry " + usd(avgEntry) : ""}; volume below`;

  const idx = index;
  const bar = barAt[idx];
  const here = byBar.get(idx) ?? [];
  const xTicks = dateTicks(times, w0, compact);

  return (
    <>
      {windowControl && <div className="bot-chart-bar">{windowControl}</div>}
      <div ref={wrap} className="bot-plot">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={ariaLabel}
          onPointerMove={(e) => onIndex(pickIndex(e, width, left, right, w0, n))}
          onPointerDown={(e) => onIndex(pickIndex(e, width, left, right, w0, n))}
        >
          {ticks1.map((value, i) => (
            <g key={"g1" + i}>
              <line
                x1={left}
                x2={right}
                y1={y1(value)}
                y2={y1(value)}
                stroke="var(--line)"
                strokeDasharray={i === 0 ? undefined : "4 6"}
              />
              <text x={left - 8} y={y1(value) + 4} textAnchor="end" fill="var(--muted)" fontSize="12">
                {axis1(value)}
              </text>
            </g>
          ))}
          {avgEntry !== null && (
            <g className="bot-avg-entry">
              <line
                x1={left}
                x2={right}
                y1={y1(avgEntry)}
                y2={y1(avgEntry)}
                stroke="var(--notice-text)"
                strokeWidth="1.5"
                strokeDasharray="2 4"
              />
              <text
                x={right - 4}
                y={y1(avgEntry) - 5}
                textAnchor="end"
                fill="var(--notice-text)"
                fontSize="12"
                fontWeight="600"
              >
                {"Avg entry " + usd(avgEntry)}
              </text>
            </g>
          )}
          <path
            d={pathOf(sample.map((i) => (close[i] === null ? null : [x(i), y1(close[i]!)])))}
            fill="none"
            stroke="var(--accent)"
            strokeWidth="2.5"
            strokeLinejoin="round"
          />
          {visibleFills.map(([i, list]) =>
            list.map((f, k) =>
              f.side === "buy" ? (
                <path
                  key={i + "-" + k}
                  className="bot-mark-buy"
                  d={up(x(i), y1(f.price) + 6)}
                  fill="var(--green)"
                  stroke="var(--control)"
                  strokeWidth="1.5"
                />
              ) : (
                <path
                  key={i + "-" + k}
                  className="bot-mark-sell"
                  d={down(x(i), y1(f.price) - 6)}
                  fill="var(--coral)"
                  stroke="var(--control)"
                  strokeWidth="1.5"
                />
              ),
            ),
          )}

          <text x={left} y={p2Top - 10} fill="var(--text)" fontSize="12" fontWeight="600">
            Volume
          </text>
          {ticks2.map((value, i) => (
            <g key={"g2" + i}>
              <line
                x1={left}
                x2={right}
                y1={y2(value)}
                y2={y2(value)}
                stroke="var(--line)"
                strokeDasharray={i === 0 ? undefined : "4 6"}
              />
              <text x={left - 8} y={y2(value) + 4} textAnchor="end" fill="var(--muted)" fontSize="12">
                {volumeText(value)}
              </text>
            </g>
          ))}
          {sample.map((i) => {
            const b = barAt[i];
            if (!b) return null;
            const w = clamp(step * stride * 0.7, 1.5, 14);
            return (
              <rect
                key={"v" + i}
                x={x(i) - w / 2}
                y={y2(b.volume)}
                width={w}
                height={Math.max(1, p2Bot - y2(b.volume))}
                rx={Math.min(2, w / 3)}
                fill="var(--muted)"
                fillOpacity={i === idx ? 0.85 : 0.45}
              />
            );
          })}

          <line
            x1={x(idx)}
            x2={x(idx)}
            y1={p1Top}
            y2={p2Bot}
            stroke="var(--muted)"
            strokeDasharray="2 5"
          />
          {close[idx] !== null && (
            <>
              <line
                x1={left}
                x2={right}
                y1={y1(close[idx]!)}
                y2={y1(close[idx]!)}
                stroke="var(--muted)"
                strokeOpacity="0.7"
                strokeDasharray="1 4"
              />
              <circle
                cx={x(idx)}
                cy={y1(close[idx]!)}
                r="5"
                fill="var(--control)"
                stroke="var(--accent)"
                strokeWidth="2.5"
              />
            </>
          )}
          {xTicks.map((tick, k) => (
            <text
              key={tick.index}
              x={x(tick.index)}
              y={height - 9}
              textAnchor={k === 0 ? "start" : k === xTicks.length - 1 ? "end" : "middle"}
              fill="var(--muted)"
              fontSize="12"
            >
              {tick.text}
            </text>
          ))}
        </svg>
      </div>
      <ul className="bot-legend" aria-label="Chart key">
        <li>
          <i className="key-line" aria-hidden="true" />
          {symbol} close
        </li>
        <li>
          <span className="key-glyph buy" aria-hidden="true">
            ▲
          </span>
          Buy fill price
        </li>
        <li>
          <span className="key-glyph sell" aria-hidden="true">
            ▼
          </span>
          Sell fill price
        </li>
        {avgEntry !== null && (
          <li>
            <i className="key-avg" aria-hidden="true" />
            Average entry
          </li>
        )}
        <li>
          <i className="key-volume" aria-hidden="true" />
          Volume
        </li>
      </ul>
      <Scrubber w0={w0} n={n} index={idx} times={times} onIndex={onIndex} />
      <div className="bot-readout">
        <p className="bot-readout-head">
          <strong>{stamp(model.curve[idx].timestamp)}</strong>
          <span>
            {symbol} · Bar {idx + 1} of {n}
          </span>
        </p>
        {bar ? (
          <dl>
            <div>
              <dt>Open</dt>
              <dd>{usd(bar.open)}</dd>
            </div>
            <div>
              <dt>High</dt>
              <dd>{usd(bar.high)}</dd>
            </div>
            <div>
              <dt>Low</dt>
              <dd>{usd(bar.low)}</dd>
            </div>
            <div>
              <dt>Close</dt>
              <dd>{usd(bar.close)}</dd>
            </div>
            <div>
              <dt>Volume</dt>
              <dd>{amount(bar.volume)}</dd>
            </div>
          </dl>
        ) : (
          <p className="bot-note">No {symbol} bar was saved at this time.</p>
        )}
        <ul className="bot-readout-events" aria-label="On this bar">
          {here.length === 0 ? (
            <li className="event-none">No {symbol} trades on this bar</li>
          ) : (
            here.map((fill, i) => (
              <li key={i} className={"event-" + fill.side}>
                {fillLine(fill)}
              </li>
            ))
          )}
        </ul>
      </div>
    </>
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
