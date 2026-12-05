import { tools, type ToolId } from "./research-tools";

/**
 * The places you can be in the workspace. To add one (for example a routines
 * screen), add its id here, an entry in `surfaces`, and a component in the
 * surface map in `components/workspace/shell.tsx`; the sidebar, phone bar and address
 * handling pick it up from this list.
 */
export const surfaces = [
  {
    id: "today",
    label: "Today",
    description: "What the marmot has for you",
  },
  {
    id: "bot",
    label: "Bot",
    description: "Paper-trading bot, risk limits and decision trace",
  },
  {
    id: "portfolio",
    label: "Portfolio",
    description: "Holdings, cash and the latest simulation",
  },
  {
    id: "tools",
    label: "Tools",
    description: "Every research tool, grouped and searchable",
  },
  {
    id: "settings",
    label: "Settings",
    description: "Watches, memory, appearance and account",
  },
] as const;

export type Surface = (typeof surfaces)[number]["id"];

export type Address = { surface: Surface; tool: ToolId | null };

/** Hashes that older links use, mapped to the surface that replaced them. */
const aliases: Record<string, Surface> = { assistant: "today", "": "today" };

const surfaceIds = new Set<string>(surfaces.map((s) => s.id));
const toolIds = new Set<string>(
  tools.filter((t) => t.id !== "catch-up").map((t) => t.id),
);

/**
 * Reads a location hash. `#today`, an empty hash and the older `#assistant`
 * all mean Today; `#tools/<id>` opens that tool inside Tools; anything
 * unrecognised falls back to Today.
 */
export function parseAddress(hash: string): Address {
  const value = hash.replace(/^#/, "");
  const [head, rest] = value.split("/", 2);
  if (head === "tools" && rest && toolIds.has(rest))
    return { surface: "tools", tool: rest as ToolId };
  if (surfaceIds.has(head)) return { surface: head as Surface, tool: null };
  return { surface: aliases[value] ?? "today", tool: null };
}

/** The hash written to the address bar for a surface (and optional tool). */
export function addressFor(surface: Surface, tool: ToolId | null = null) {
  return "#" + (tool ? "tools/" + tool : surface);
}

/** True when two hashes point at the same place (`#assistant` equals `#today`). */
export function sameAddress(a: string, b: string) {
  const x = parseAddress(a),
    y = parseAddress(b);
  return x.surface === y.surface && x.tool === y.tool;
}
