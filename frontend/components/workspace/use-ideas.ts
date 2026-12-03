"use client";
import { useEffect, useSyncExternalStore } from "react";
import { api } from "@/lib/client";
import type { BriefIdea } from "@/lib/briefing";

/**
 * Statistical research ideas the backend screened from recorded data. One
 * shared copy serves every place that shows suggestions, fetched once and
 * refreshed at most every few minutes. A failed or odd reply means no ideas,
 * never an error on screen.
 */
const STALE_MS = 5 * 60_000;
let owner: string | null = null;
let ideas: readonly BriefIdea[] = [];
let fetchedAt = 0;
let inflight = false;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

const text = (v: unknown) => (typeof v === "string" ? v.trim() : "");

/** Reads the API's idea list defensively; anything unexpected is dropped. */
export function parseIdeas(value: unknown): BriefIdea[] {
  const list = (value as { ideas?: unknown } | null)?.ideas;
  if (!Array.isArray(list)) return [];
  return list.flatMap((raw): BriefIdea[] => {
    if (!raw || typeof raw !== "object") return [];
    const idea = raw as Record<string, unknown>;
    const action = (idea.action ?? {}) as Record<string, unknown>;
    const id = text(idea.id),
      title = text(idea.title),
      prompt = text(action.prompt);
    return id && title && prompt
      ? [
          {
            id,
            title,
            metric: text(idea.metric_label),
            summary: text(idea.summary),
            prompt,
          },
        ]
      : [];
  });
}

async function refreshIdeas(user: string) {
  if (inflight) return;
  inflight = true;
  try {
    const next = parseIdeas(await api<unknown>("companion/ideas"));
    if (owner === user) {
      ideas = next;
      fetchedAt = Date.now();
      emit();
    }
  } catch {
    if (owner === user) fetchedAt = Date.now();
  } finally {
    inflight = false;
  }
}

/** The current ideas for this account, fetched when first needed. */
export function useIdeas(user: string | null): readonly BriefIdea[] {
  const list = useSyncExternalStore(
    (notify) => {
      listeners.add(notify);
      return () => listeners.delete(notify);
    },
    () => ideas,
    () => ideas,
  );
  useEffect(() => {
    if (!user) return;
    if (owner !== user) {
      owner = user;
      ideas = [];
      fetchedAt = 0;
      emit();
    }
    if (Date.now() - fetchedAt > STALE_MS) void refreshIdeas(user);
  }, [user]);
  return owner === user ? list : [];
}
