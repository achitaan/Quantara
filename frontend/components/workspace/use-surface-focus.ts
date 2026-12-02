"use client";
import { useEffect, useRef } from "react";
import { useWorkspace } from "./workspace-provider";

/**
 * Moves keyboard focus to a screen's heading when the screen opens because
 * the user navigated (not on the first load), so screen readers announce
 * where they are and keyboard users start at the top.
 */
export function useSurfaceFocus<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const { moves } = useWorkspace();
  const movesAtMount = useRef(moves);
  useEffect(() => {
    if (movesAtMount.current > 0) ref.current?.focus({ preventScroll: true });
  }, []);
  return ref;
}
