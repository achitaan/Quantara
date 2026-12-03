/**
 * Links that come from outside (web search results, filings, papers) are data,
 * never trusted markup. Only plain http(s) addresses are ever made clickable.
 */
export function safeHref(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const url = value.trim();
  if (!/^https?:\/\/[^\s]+$/i.test(url)) return undefined;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:"
      ? url
      : undefined;
  } catch {
    return undefined;
  }
}

/** The host of a link, for a quiet "where this goes" hint. */
export function hostOf(href: string) {
  try {
    return new URL(href).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

/** Escapes what would end a markdown link early, so a URL stays one link. */
export function markdownUrl(href: string) {
  return href.replace(/[()<>\s]/g, (c) =>
    /\s/.test(c)
      ? encodeURIComponent(c)
      : "%" + c.charCodeAt(0).toString(16).toUpperCase().padStart(2, "0"),
  );
}
