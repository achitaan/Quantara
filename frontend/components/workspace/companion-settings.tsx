"use client";
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { api } from "@/lib/client";
import {
  problemText,
  proactivityLevels,
  routineLabels,
  statusWord,
  weekdays,
  type CompanionSettings,
  type CompanionSettingsUpdate,
  type Routine,
  type RoutineId,
  type RoutineRun,
} from "@/lib/routines";
import { useWorkspace } from "./workspace-provider";

/** One thing the user can change about a routine, besides turning it on. */
interface Param {
  key: string;
  label: string;
  kind: "time" | "number" | "checkbox" | "weekday";
  min?: number;
  max?: number;
  step?: number | "any";
  help?: string;
}

const params: Partial<Record<RoutineId, Param[]>> = {
  morning_brief: [{ key: "time", label: "Time of day", kind: "time" }],
  portfolio_check: [
    {
      key: "concentration_limit_percent",
      label: "Concentration limit (%)",
      kind: "number",
      min: 1,
      max: 100,
      step: "any",
      help: "Tell me when one position grows past this share of the portfolio.",
    },
    {
      key: "report_changes",
      label: "Also tell me when my holdings change",
      kind: "checkbox",
    },
  ],
  cash_flow: [
    {
      key: "days_ahead",
      label: "Look ahead (days)",
      kind: "number",
      min: 1,
      max: 90,
      step: 1,
    },
    {
      key: "starting_balance",
      label: "Starting balance",
      kind: "number",
      step: "any",
      help: "The balance the shortfall check starts from.",
    },
  ],
  weekly_review: [
    { key: "weekday", label: "Day", kind: "weekday" },
    { key: "time", label: "Time of day", kind: "time" },
  ],
  follow_up: [
    {
      key: "after_days",
      label: "Nudge me after (days)",
      kind: "number",
      min: 1,
      max: 30,
      step: 1,
      help: "How long something stays unresolved before I mention it.",
    },
  ],
};

const noParams: Param[] = [];
const defaultQuiet = { enabled: true, start: "22:00", end: "07:00" };

type Problem = { scope: string; text: string };

/** Loads and saves the proactive settings and the routine list. */
function useCompanionSettings() {
  const [settings, setSettings] = useState<CompanionSettings | null>(null);
  const [routines, setRoutines] = useState<Routine[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);

  const reloadRoutines = useCallback(async () => {
    try {
      setRoutines(await api<Routine[]>("companion/routines"));
    } catch {
      // Keep showing the last list; settings changes are still saved.
    }
  }, []);

  const load = useCallback(async () => {
    setLoadError("");
    try {
      const [next, list] = await Promise.all([
        api<CompanionSettings>("companion/settings"),
        api<Routine[]>("companion/routines"),
      ]);
      if (!next || typeof next.proactivity !== "string" || !Array.isArray(list))
        throw new Error("The server sent something unexpected.");
      setSettings(next);
      setRoutines(list);
    } catch (e) {
      setLoadError(
        e instanceof Error ? problemText(e.message) : "Could not load.",
      );
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  /** Saves part of the settings; the server answers with all of them. */
  const save = useCallback(
    async (scope: string, patch: CompanionSettingsUpdate) => {
      setPending(scope);
      setProblem(null);
      setSaved(null);
      try {
        setSettings(
          await api<CompanionSettings>("companion/settings", patch, "PUT"),
        );
        setSaved(scope);
        await reloadRoutines();
        return true;
      } catch (e) {
        setProblem({
          scope,
          text:
            e instanceof Error
              ? problemText(e.message)
              : "These settings could not be saved.",
        });
        return false;
      } finally {
        setPending(null);
      }
    },
    [reloadRoutines],
  );

  return {
    settings,
    routines,
    loadError,
    load,
    problem,
    saved,
    pending,
    save,
    reloadRoutines,
  };
}
type Model = ReturnType<typeof useCompanionSettings>;

function Notes({ model, scope }: { model: Model; scope: string }) {
  return (
    <>
      <p className="form-problem" role="alert">
        {model.problem?.scope === scope ? model.problem.text : ""}
      </p>
      <p className="form-saved" role="status">
        {model.saved === scope ? "Saved." : ""}
      </p>
    </>
  );
}

/**
 * A labelled field. The label is only the label; any help text is tied to the
 * control with `aria-describedby`, so a screen reader hears them separately.
 */
function Field({
  label,
  help,
  children,
}: {
  label: string;
  help?: ReactNode;
  children: (control: { id: string; "aria-describedby"?: string }) => ReactNode;
}) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children({ id, "aria-describedby": help ? id + "-help" : undefined })}
      {help && <small id={id + "-help"}>{help}</small>}
    </div>
  );
}

function deviceZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone;
  } catch {
    return "";
  }
}

function zoneNames() {
  try {
    return (
      (
        Intl as unknown as { supportedValuesOf?: (k: string) => string[] }
      ).supportedValuesOf?.("timeZone") ?? []
    );
  } catch {
    return [];
  }
}

function when(value?: string | null) {
  const at = value ? new Date(value) : null;
  if (!at || Number.isNaN(at.getTime())) return null;
  return (
    <time dateTime={at.toISOString()}>
      {at.toLocaleString(undefined, {
        weekday: "short",
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
      })}
    </time>
  );
}

/** How often to reach out, and in what voice. */
function LevelSection({ model }: { model: Model }) {
  const { settings, pending } = model;
  const busy = pending !== null;
  const current = proactivityLevels.find((l) => l.id === settings?.proactivity);
  return (
    <section className="settings-block" aria-labelledby="settings-level">
      <div className="settings-label">
        <h2 id="settings-level">How often I reach out</h2>
        <p>
          I write to you on Today by myself. Choose how much, and the routines
          below follow.
        </p>
      </div>
      <div className="settings-body">
        {!settings ? (
          <LoadState model={model} />
        ) : (
          <>
            <fieldset className="level-picker" disabled={busy}>
              <legend className="sr-only">Proactivity</legend>
              {proactivityLevels.map((level) => (
                <label
                  key={level.id}
                  data-disabled={
                    level.id === "custom" && settings.proactivity !== "custom"
                      ? true
                      : undefined
                  }
                >
                  <input
                    type="radio"
                    name="proactivity"
                    value={level.id}
                    checked={settings.proactivity === level.id}
                    disabled={
                      level.id === "custom" && settings.proactivity !== "custom"
                    }
                    onChange={() =>
                      void model.save("level", { proactivity: level.id })
                    }
                  />
                  <span>
                    <strong>{level.name}</strong>
                    <small>{level.blurb}</small>
                  </span>
                </label>
              ))}
            </fieldset>
            <p className="level-note">
              {current?.id === "custom"
                ? "You have chosen your own mix. Turn routines on or off below."
                : "Picking a level switches the routines below on or off. Custom appears when you change one yourself."}
            </p>
            <fieldset className="tone-picker" disabled={busy}>
              <legend className="settings-legend">Detail in my notes</legend>
              <div className="segmented">
                {(["brief", "detailed"] as const).map((tone) => (
                  <label key={tone}>
                    <input
                      type="radio"
                      name="tone"
                      value={tone}
                      checked={settings.tone === tone}
                      onChange={() => void model.save("level", { tone })}
                    />
                    <span>{tone === "brief" ? "Brief" : "Detailed"}</span>
                  </label>
                ))}
              </div>
            </fieldset>
            <Notes model={model} scope="level" />
          </>
        )}
      </div>
    </section>
  );
}

function LoadState({ model }: { model: Model }) {
  return model.loadError ? (
    <div className="load-problem" role="alert">
      <p>I couldn’t load these settings. {model.loadError}</p>
      <button type="button" onClick={() => void model.load()}>
        Try again
      </button>
    </div>
  ) : (
    <p className="quiet-note" role="status">
      Loading…
    </p>
  );
}

/** Time zone, quiet hours and weekdays. */
function TimingSection({ model }: { model: Model }) {
  const { settings, pending } = model;
  const savedQuiet = settings?.quiet_hours ?? defaultQuiet;
  const saved = {
    timezone: settings?.timezone ?? "",
    quiet: savedQuiet,
    weekdaysOnly: settings?.weekdays_only ?? false,
  };
  const [timezone, setTimezone] = useState(saved.timezone);
  const [quiet, setQuiet] = useState(saved.quiet);
  const [weekdaysOnly, setWeekdaysOnly] = useState(saved.weekdaysOnly);
  // Follow what the server holds, but never wipe edits for an unrelated save.
  useEffect(() => {
    setTimezone(settings?.timezone ?? "");
    setQuiet({
      enabled: savedQuiet.enabled,
      start: savedQuiet.start,
      end: savedQuiet.end,
    });
    setWeekdaysOnly(settings?.weekdays_only ?? false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    settings?.timezone,
    savedQuiet.enabled,
    savedQuiet.start,
    savedQuiet.end,
    settings?.weekdays_only,
  ]);
  const zones = useMemo(zoneNames, []);
  const device = useMemo(deviceZone, []);
  const dirty =
    timezone !== saved.timezone ||
    quiet.enabled !== saved.quiet.enabled ||
    quiet.start !== saved.quiet.start ||
    quiet.end !== saved.quiet.end ||
    weekdaysOnly !== saved.weekdaysOnly;

  function submit(event: FormEvent) {
    event.preventDefault();
    void model.save("timing", {
      timezone: timezone.trim(),
      quiet_hours: quiet,
      weekdays_only: weekdaysOnly,
    });
  }
  return (
    <section className="settings-block" aria-labelledby="settings-timing">
      <div className="settings-label">
        <h2 id="settings-timing">Timing and quiet hours</h2>
        <p>
          When I may write, in your time zone. A routine that falls due in quiet
          hours waits until they end. Price alerts are market events, so quiet
          hours never delay them.
        </p>
      </div>
      <div className="settings-body">
        {!settings ? (
          <LoadState model={model} />
        ) : (
          <form className="settings-form" onSubmit={submit}>
            <fieldset disabled={pending !== null}>
              <legend className="sr-only">Timing</legend>
              <Field
                label="Time zone"
                help={
                  <>
                    An IANA name such as America/Toronto.
                    {device && device !== timezone && (
                      <>
                        {" "}
                        <button
                          type="button"
                          className="link-button"
                          onClick={() => setTimezone(device)}
                        >
                          Use this device’s ({device})
                        </button>
                      </>
                    )}
                  </>
                }
              >
                {(a) => (
                  <>
                    <input
                      {...a}
                      value={timezone}
                      onChange={(e) => setTimezone(e.target.value)}
                      list="zone-names"
                      autoComplete="off"
                      spellCheck={false}
                      required
                    />
                    <datalist id="zone-names">
                      {zones.map((z) => (
                        <option key={z} value={z} />
                      ))}
                    </datalist>
                  </>
                )}
              </Field>

              <label className="check">
                <input
                  type="checkbox"
                  checked={quiet.enabled}
                  onChange={(e) =>
                    setQuiet({ ...quiet, enabled: e.target.checked })
                  }
                />
                <span>Keep quiet hours</span>
              </label>
              <div className="field-row">
                <Field label="Quiet from">
                  {(a) => (
                    <input
                      {...a}
                      type="time"
                      value={quiet.start}
                      disabled={!quiet.enabled}
                      onChange={(e) =>
                        setQuiet({ ...quiet, start: e.target.value })
                      }
                      required
                    />
                  )}
                </Field>
                <Field label="until">
                  {(a) => (
                    <input
                      {...a}
                      type="time"
                      value={quiet.end}
                      disabled={!quiet.enabled}
                      onChange={(e) =>
                        setQuiet({ ...quiet, end: e.target.value })
                      }
                      required
                    />
                  )}
                </Field>
              </div>
              <label className="check">
                <input
                  type="checkbox"
                  checked={weekdaysOnly}
                  onChange={(e) => setWeekdaysOnly(e.target.checked)}
                />
                <span>Weekdays only: no routines on Saturday or Sunday</span>
              </label>
            </fieldset>
            <div className="button-row">
              <button
                className="primary"
                type="submit"
                disabled={!dirty || pending !== null}
              >
                Save timing
              </button>
            </div>
            <Notes model={model} scope="timing" />
          </form>
        )}
      </div>
    </section>
  );
}

/** One routine: on or off, when it runs, what it last did, its own settings. */
function RoutineCard({
  routine,
  model,
  config,
}: {
  routine: Routine;
  model: Model;
  config: Record<string, unknown>;
}) {
  const { agent, navigate, arrivals } = useWorkspace();
  const fields = params[routine.id] ?? noParams;
  const scope = "routine:" + routine.id;
  const busy = model.pending !== null;
  const [draft, setDraft] = useState<Record<string, string | boolean>>({});
  const [running, setRunning] = useState(false);
  const [run, setRun] = useState<RoutineRun | null>(null);
  const [runError, setRunError] = useState("");
  const [fieldError, setFieldError] = useState("");

  const initialKey = JSON.stringify(fields.map((f) => config[f.key] ?? null));
  const initial = useMemo(() => {
    const out: Record<string, string | boolean> = {};
    for (const f of fields) {
      const value = config[f.key];
      out[f.key] = f.kind === "checkbox" ? Boolean(value) : String(value ?? "");
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialKey]);
  useEffect(() => {
    setDraft(initial);
    setFieldError("");
  }, [initial]);
  const dirty = fields.some((f) => draft[f.key] !== initial[f.key]);

  function submit(event: FormEvent) {
    event.preventDefault();
    const patch: Record<string, unknown> = {};
    for (const f of fields) {
      const value = draft[f.key];
      if (f.kind === "number") {
        const n = Number(value);
        if (String(value).trim() === "" || !Number.isFinite(n)) {
          setFieldError(f.label + ": enter a number.");
          return;
        }
        patch[f.key] = n;
      } else patch[f.key] = value;
    }
    setFieldError("");
    void model.save(scope, {
      routines: { [routine.id]: patch },
    } as CompanionSettingsUpdate);
  }

  async function runNow() {
    setRunning(true);
    setRunError("");
    setRun(null);
    try {
      const result = await api<RoutineRun>(
        "companion/routines/" + routine.id + "/run",
        {},
      );
      setRun(result);
      if (result.entry) agent.acknowledge(result.entry.id);
      await Promise.all([
        model.reloadRoutines(),
        agent.refresh().catch(() => undefined),
        arrivals.refresh(),
      ]);
    } catch (e) {
      setRunError(
        e instanceof Error ? problemText(e.message) : "It could not run.",
      );
    } finally {
      setRunning(false);
    }
  }

  function show(id: number) {
    navigate("today");
    setTimeout(() => {
      const card = document.getElementById("entry-" + id);
      card?.scrollIntoView({ block: "center" });
      card?.focus({ preventScroll: true });
    }, 120);
  }

  const last = routine.last_result;
  const next = when(routine.next_due_at);
  return (
    <li className="routine" data-enabled={routine.enabled}>
      <div className="routine-head">
        <div>
          <h3>{routine.title}</h3>
          <p>{routine.description}</p>
        </div>
        <label className="switch">
          <input
            type="checkbox"
            role="switch"
            checked={routine.enabled}
            disabled={busy}
            aria-label={routine.title}
            onChange={(e) =>
              void model.save(scope, {
                routines: { [routine.id]: { enabled: e.target.checked } },
              } as CompanionSettingsUpdate)
            }
          />
          <span aria-hidden="true">{routine.enabled ? "On" : "Off"}</span>
        </label>
      </div>

      <dl className="routine-facts">
        <div>
          <dt>Schedule</dt>
          <dd>{routine.schedule}</dd>
        </div>
        <div>
          <dt>Next</dt>
          <dd>
            {routine.enabled
              ? (next ?? "Only when there is something to say")
              : "Off, so it will not run by itself"}
          </dd>
        </div>
        <div>
          <dt>Last run</dt>
          <dd>
            {last ? (
              <>
                <strong>{statusWord[last.status]}</strong> {when(last.at)}
                {last.message && <small>{last.message}</small>}
              </>
            ) : (
              "Has not run yet"
            )}
          </dd>
        </div>
      </dl>

      {fields.length > 0 && (
        <form className="routine-form" onSubmit={submit}>
          <fieldset disabled={busy}>
            <legend className="sr-only">{routine.title} settings</legend>
            {fields.map((f) =>
              f.kind === "checkbox" ? (
                <label className="check" key={f.key}>
                  <input
                    type="checkbox"
                    checked={Boolean(draft[f.key])}
                    onChange={(e) =>
                      setDraft({ ...draft, [f.key]: e.target.checked })
                    }
                  />
                  <span>{f.label}</span>
                </label>
              ) : (
                <Field key={f.key} label={f.label} help={f.help}>
                  {(a) =>
                    f.kind === "weekday" ? (
                      <select
                        {...a}
                        value={String(draft[f.key] ?? "")}
                        onChange={(e) =>
                          setDraft({ ...draft, [f.key]: e.target.value })
                        }
                      >
                        {weekdays.map((d) => (
                          <option key={d} value={d}>
                            {d[0].toUpperCase() + d.slice(1)}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input
                        {...a}
                        type={f.kind === "time" ? "time" : "number"}
                        inputMode={f.kind === "number" ? "decimal" : undefined}
                        min={f.min}
                        max={f.max}
                        step={f.step}
                        required
                        value={String(draft[f.key] ?? "")}
                        onChange={(e) =>
                          setDraft({ ...draft, [f.key]: e.target.value })
                        }
                      />
                    )
                  }
                </Field>
              ),
            )}
          </fieldset>
          <button className="primary" type="submit" disabled={!dirty || busy}>
            Save {routineLabels[routine.id].toLowerCase()}
          </button>
        </form>
      )}
      {fieldError && (
        <p className="form-problem" role="alert">
          {fieldError}
        </p>
      )}
      <Notes model={model} scope={scope} />

      <div className="routine-run">
        <button type="button" disabled={running} onClick={() => void runNow()}>
          {running ? "Running…" : "Run now"}
          <span className="sr-only"> {routine.title}</span>
        </button>
        <p role="status">
          {runError ? (
            <span className="form-problem">{runError}</span>
          ) : run ? (
            <>
              <strong>{statusWord[run.status]}.</strong> {run.message}{" "}
              {run.entry && (
                <button
                  type="button"
                  className="link-button"
                  onClick={() => show(run.entry!.id)}
                >
                  Show on Today
                </button>
              )}
            </>
          ) : (
            "Runs it once, right now, whatever the schedule."
          )}
        </p>
      </div>
    </li>
  );
}

function RoutinesSection({ model }: { model: Model }) {
  const { settings, routines } = model;
  return (
    <section className="settings-block" aria-labelledby="settings-routines">
      <div className="settings-label">
        <h2 id="settings-routines">Routines</h2>
        <p>
          Each one posts to Today only when it has something worth saying. The
          numbers always come from your recorded data.
        </p>
      </div>
      <div className="settings-body">
        {!settings || !routines ? (
          <LoadState model={model} />
        ) : (
          <ul className="routine-list">
            {routines.map((routine) => (
              <RoutineCard
                key={routine.id}
                routine={routine}
                model={model}
                config={
                  (settings.routines?.[routine.id] ?? {}) as Record<
                    string,
                    unknown
                  >
                }
              />
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

/** The three settings sections for the marmot's proactive behaviour. */
export function ProactiveSettings() {
  const model = useCompanionSettings();
  return (
    <>
      <LevelSection model={model} />
      <RoutinesSection model={model} />
      <TimingSection model={model} />
    </>
  );
}
