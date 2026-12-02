"use client";
import { useEffect, useRef } from "react";
import { FieldTools } from "@/components/field-tools";
import { findTool } from "@/lib/research-tools";
import { addressFor, surfaces } from "@/lib/surfaces";
import { ToolPanels } from "./tool-panels";
import { useWorkspace } from "./workspace-provider";

/**
 * An open tool on its own page, at `#tools/<id>`. A page rather than a panel
 * inside the conversation because the forms, live job progress and result
 * charts need the full width, and because it can be linked, reloaded and
 * reached with the back button. Results are still posted to the timeline by
 * the backend, exactly as before.
 */
export function ToolView() {
  const { section, closeTool, toolPreset, toolFocusTick, toolOrigin } =
    useWorkspace();
  const tool = findTool(section);
  const title = useRef<HTMLHeadingElement>(null);
  // Choosing again (even the same tool) brings focus back to the heading.
  useEffect(() => {
    title.current?.focus({ preventScroll: true });
    document.getElementById("workspace-content")?.scrollTo({ top: 0 });
  }, [section, toolFocusTick]);
  if (!tool) return null;
  const origin = surfaces.find((s) => s.id === toolOrigin);
  return (
    <div className="tool-page">
      <nav className="crumbs" aria-label="Breadcrumb">
        <a href={addressFor("tools")}>Tools</a>
        <span aria-hidden="true"> / </span>
        <span>{tool.group}</span>
      </nav>
      <section
        className="action-sheet tool-sheet"
        key={tool.id}
        aria-labelledby="active-tool-title"
      >
        <div className="action-title">
          <div>
            <p>{tool.group}</p>
            <h1 id="active-tool-title" tabIndex={-1} ref={title}>
              {tool.name}
            </h1>
            <p className="tool-description">{tool.description}</p>
          </div>
          <button
            className="tool-close"
            type="button"
            aria-label="Close tool"
            title={origin ? "Back to " + origin.label : "Close"}
            onClick={() => {
              closeTool();
              // After the screen has changed, or Today would take the focus.
              setTimeout(
                () => document.getElementById("ask-input")?.focus(),
                0,
              );
            }}
          >
            ×
          </button>
        </div>
        {section === "memory" || section === "watches" ? (
          <FieldTools
            key={JSON.stringify(toolPreset) ?? section}
            preset={toolPreset}
            mode={section === "memory" ? "Memory" : "Market watches"}
          />
        ) : (
          <ToolPanels />
        )}
      </section>
    </div>
  );
}
