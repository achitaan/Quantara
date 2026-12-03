"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/client";
import type { components } from "@/lib/api-types";
import { problemText } from "@/lib/routines";
import { useWorkspace } from "./workspace-provider";

type Proposal = components["schemas"]["ProposalView"];

/** Only what the card needs, from whatever the server sent. */
function pending(value: unknown): Proposal[] {
  return Array.isArray(value)
    ? value.filter(
        (p): p is Proposal =>
          Boolean(p) &&
          typeof p === "object" &&
          typeof (p as Proposal).id === "string" &&
          typeof (p as Proposal).title === "string",
      )
    : [];
}

const SHOWN = 2;

/**
 * Things the marmot suggests doing, waiting for one tap. Nothing runs until
 * you approve it, and dismissing it changes nothing. Shown just above the
 * message box on Today.
 */
export function ProposalCards() {
  const { agent, refresh, user } = useWorkspace();
  const [list, setList] = useState<Proposal[]>([]);
  const [working, setWorking] = useState<string | null>(null);
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [said, setSaid] = useState("");
  const alive = useRef(true);
  // A proposal usually arrives with a reply, so look again when the timeline grows.
  const newest = agent.entries.reduce((m, e) => Math.max(m, e.id), 0);

  const load = useCallback(async () => {
    try {
      const next = pending(
        await api<unknown>("companion/proposals?status=pending"),
      );
      if (alive.current) setList(next);
    } catch {
      // Without proposals Today simply shows nothing extra.
    }
  }, []);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  useEffect(() => {
    if (user) void load();
  }, [load, user, newest]);
  useEffect(() => {
    if (!said) return;
    const timer = setTimeout(() => setSaid(""), 6000);
    return () => clearTimeout(timer);
  }, [said]);

  async function resolve(p: Proposal, action: "approve" | "dismiss") {
    setWorking(p.id);
    setSaid("");
    setProblems(({ [p.id]: _gone, ...rest }) => rest);
    try {
      const result = await api<Partial<Proposal>>(
        "companion/proposals/" + p.id + "/" + action,
        {},
      );
      if (result?.status === "pending" && result.error)
        throw new Error(result.error);
      setSaid(
        action === "approve"
          ? "Approved. " + (result?.result_summary ?? "")
          : "Dismissed.",
      );
      setList((old) => old.filter((x) => x.id !== p.id));
      await Promise.all([
        refresh().catch(() => undefined),
        agent.refresh().catch(() => undefined),
        load(),
      ]);
    } catch (e) {
      setProblems((old) => ({
        ...old,
        [p.id]:
          e instanceof Error ? problemText(e.message) : "That did not work.",
      }));
    } finally {
      if (alive.current) setWorking(null);
    }
  }

  if (!list.length)
    return said ? (
      <p className="proposal-said" role="status">
        {said}
      </p>
    ) : null;
  return (
    <section className="proposals" aria-label="Waiting for your OK">
      <ul>
        {list.slice(0, SHOWN).map((p) => (
          <li key={p.id} className="proposal">
            <div className="proposal-text">
              <strong>{p.title}</strong>
              {p.summary && <p>{p.summary}</p>}
            </div>
            <div className="proposal-actions">
              <button
                type="button"
                className="primary"
                disabled={working !== null}
                onClick={() => void resolve(p, "approve")}
              >
                Approve<span className="sr-only"> {p.title}</span>
              </button>
              <button
                type="button"
                disabled={working !== null}
                onClick={() => void resolve(p, "dismiss")}
              >
                Dismiss<span className="sr-only"> {p.title}</span>
              </button>
            </div>
            {problems[p.id] && (
              <p className="form-problem" role="alert">
                {problems[p.id]}
              </p>
            )}
          </li>
        ))}
      </ul>
      {list.length > SHOWN && (
        <p className="proposal-more">{list.length - SHOWN} more waiting.</p>
      )}
      <p className="proposal-said" role="status">
        {said}
      </p>
    </section>
  );
}
