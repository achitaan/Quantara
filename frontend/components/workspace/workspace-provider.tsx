"use client";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  api,
  record,
  upload,
  type Job,
  type Json,
  type Market,
  type Portfolio,
  type RecordData,
  type Strategy,
} from "@/lib/client";
import { text } from "@/lib/format";
import type { ToolId } from "@/lib/research-tools";
import { get } from "./form-data";
import {
  addressFor,
  parseAddress,
  sameAddress,
  type Surface,
} from "@/lib/surfaces";
import { useAgentState } from "./agent-state";
import { useArrivals } from "./use-arrivals";

export type WatchPreset = {
  symbol?: string;
  direction?: "above" | "below";
  percent?: number;
};

function useWorkspaceState() {
  const [user, setUser] = useState<string | null>(null),
    [checking, setChecking] = useState(true);
  const [section, setSection] = useState<ToolId | null>(null);
  const [surface, setSurface] = useState<Surface>("today");
  // Where the open tool was reached from, so closing it returns there.
  const [toolOrigin, setToolOrigin] = useState<Surface>("tools");
  const [toolPreset, setToolPreset] = useState<WatchPreset>();
  // Counts in-app moves so a screen knows when to move keyboard focus.
  const [moves, setMoves] = useState(0);
  const [toolFocusTick, setToolFocusTick] = useState(0);
  useEffect(() => {
    function syncLocation() {
      const address = parseAddress(window.location.hash);
      setSurface(address.surface);
      setSection(address.tool);
      setMoves((n) => n + 1);
    }
    const address = parseAddress(window.location.hash);
    setSurface(address.surface);
    setSection(address.tool);
    window.addEventListener("popstate", syncLocation);
    window.addEventListener("hashchange", syncLocation);
    return () => {
      window.removeEventListener("popstate", syncLocation);
      window.removeEventListener("hashchange", syncLocation);
    };
  }, []);
  /** Moves to a surface (and optionally a tool), recording it in history. */
  function go(next: Surface, tool: ToolId | null = null) {
    const hash = addressFor(next, tool);
    if (!sameAddress(window.location.hash, hash))
      window.history.pushState(
        null,
        "",
        window.location.pathname + window.location.search + hash,
      );
    setSurface(next);
    setSection(tool);
    setMoves((n) => n + 1);
    document.getElementById("workspace-content")?.scrollTo({ top: 0 });
  }
  function navigate(destination: Surface) {
    go(destination);
    setError("");
  }
  const ownJobs = useRef(new Set<string>());
  const isOwnJob = useCallback((id: string) => ownJobs.current.has(id), []);
  const [portfolios, setPortfolios] = useState<Portfolio[]>([]),
    [datasets, setDatasets] = useState<Market[]>([]),
    [strategies, setStrategies] = useState<Strategy[]>([]);
  const [backtests, setBacktests] = useState<RecordData[]>([]),
    [papers, setPapers] = useState<RecordData[]>([]);
  const [signals, setSignals] = useState<RecordData[]>([]),
    [models, setModels] = useState<RecordData[]>([]),
    [documents, setDocuments] = useState<RecordData[]>([]);
  const [reports, setReports] = useState<RecordData[]>([]),
    [jobs, setJobs] = useState<Job[]>([]),
    [cashbook, setCashbook] = useState<Json[]>([]);
  const [health, setHealth] = useState<Record<string, Json>>({}),
    [toolResults, setToolResults] = useState<Partial<Record<ToolId, unknown>>>(
      {},
    ),
    [error, setError] = useState("");
  const jobTools = useRef(new Map<string, ToolId>());
  const result = section ? (toolResults[section] ?? null) : null;
  function setResult(value: unknown, tool = section) {
    if (tool) setToolResults((old) => ({ ...old, [tool]: value }));
  }
  const [busy, setBusy] = useState(false),
    [selectedPortfolio, setPortfolio] = useState(""),
    [selectedDataset, setDataset] = useState("");
  const [allocationMode, setAllocationMode] = useState(false);
  const [simulationResult, setSimulationResult] = useState<unknown>(null);
  const simulationResultsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (simulationResult && simulationResultsRef.current) {
      const frame = requestAnimationFrame(() =>
        simulationResultsRef.current?.scrollIntoView({
          behavior: "smooth",
          block: "start",
        }),
      );
      return () => cancelAnimationFrame(frame);
    }
  }, [simulationResult]);
  const [useRag, setUseRag] = useState(true);
  const [trainingResult, setTrainingResult] = useState<unknown>(null);
  const [liveJobs, setLiveJobs] = useState<Record<string, Job>>({});
  const trainingResultsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (trainingResult && trainingResultsRef.current)
      trainingResultsRef.current?.scrollIntoView({
        block: "start",
        behavior: "smooth",
      });
  }, [trainingResult]);
  const [pendingJobs, setPendingJobs] = useState<string[]>([]);
  const [preferences, setPreferences] = useState<{
    watchlist: string[];
    theme: "dark" | "light";
  }>({ watchlist: [], theme: "light" });
  const [themeReady, setThemeReady] = useState(false);
  const [savingTheme, setSavingTheme] = useState(false);
  const deviceTheme = useRef<"dark" | "light" | null>(null);
  useEffect(() => {
    try {
      const stored = localStorage.getItem("quantara-theme");
      if (stored === "light" || stored === "dark") {
        deviceTheme.current = stored;
        setPreferences((v) => ({ ...v, theme: stored }));
      }
    } catch {
      /* Appearance also works when browser storage is unavailable. */
    }
    setThemeReady(true);
  }, []);
  useEffect(() => {
    if (!themeReady) return;
    document.documentElement.dataset.theme = preferences.theme;
    try {
      localStorage.setItem("quantara-theme", preferences.theme);
    } catch {
      /* Optional browser cache. */
    }
  }, [preferences.theme, themeReady]);
  async function toggleTheme() {
    const next = {
      watchlist: preferences.watchlist,
      theme:
        preferences.theme === "light" ? ("dark" as const) : ("light" as const),
    };
    deviceTheme.current = next.theme;
    setPreferences(next);
    if (!user) return;
    setError("");
    setSavingTheme(true);
    setBusy(true);
    try {
      const saved = await api<typeof next>("settings", next, "PUT");
      setPreferences({
        watchlist: saved.watchlist,
        theme: deviceTheme.current || saved.theme,
      });
    } catch {
      setError(
        "Appearance changed on this device, but could not sync to your account. Check that the local service is running.",
      );
    } finally {
      setSavingTheme(false);
      setBusy(false);
    }
  }
  const refresh = useCallback(async () => {
    const [p, d, s, b, a, n, m, r, j, doc, cb, h, prefs, scope] =
      await Promise.all([
        api<Portfolio[]>("portfolios"),
        api<Market[]>("market"),
        api<Strategy[]>("strategies"),
        api<RecordData[]>("backtests"),
        api<RecordData[]>("paper-accounts"),
        api<RecordData[]>("signals"),
        api<RecordData[]>("models"),
        api<RecordData[]>("reports"),
        api<Job[]>("jobs?include_results=false"),
        api<RecordData[]>("documents"),
        api<{ transactions: Json[] }>("cashflow/transactions"),
        api<Record<string, Json>>("health"),
        api<{ watchlist: string[]; theme: "dark" | "light" }>("settings"),
        api<{ portfolio_id?: string; dataset_id?: string; use_rag?: boolean }>(
          "companion/context",
        ),
      ]);
    setPortfolios(p);
    setDatasets(d);
    setStrategies(s);
    setBacktests(b);
    setPapers(a);
    setSignals(n);
    setModels(m);
    setReports(r);
    setJobs(j);
    setDocuments(doc);
    setCashbook(cb.transactions);
    setHealth(h);
    setPreferences({ ...prefs, theme: deviceTheme.current || prefs.theme });
    setPortfolio((v) =>
      p.some((x) => x.id === scope.portfolio_id)
        ? scope.portfolio_id!
        : p.some((portfolio) => portfolio.id === v)
          ? v
          : p[0]?.id || "",
    );
    setDataset((v) =>
      d.some((x) => x.id === scope.dataset_id)
        ? scope.dataset_id!
        : d.some((x) => x.id === v)
          ? v
          : d[0]?.id || "",
    );
    setUseRag(scope.use_rag ?? true);
  }, []);
  useEffect(() => {
    async function bootstrap() {
      try {
        const authenticated = await api<{ username: string }>("auth/me").catch(
          () => null,
        );
        if (!authenticated) return;
        setUser(authenticated.username);
        await refresh();
      } catch (e) {
        setError(e instanceof Error ? e.message : "Workspace could not load.");
      } finally {
        setChecking(false);
      }
    }
    void bootstrap();
  }, [refresh]);
  useEffect(() => {
    if (
      !user ||
      (!pendingJobs.length &&
        !jobs.some((j) => j.status === "running" || j.status === "queued"))
    )
      return;
    let cancelled = false;
    let polling = false;
    const timer = setInterval(async () => {
      if (polling || cancelled) return;
      polling = true;
      try {
        const next = await api<Job[]>("jobs?include_results=false");
        if (cancelled) return;
        const completedSummaries = next.filter(
          (j) =>
            j.status === "complete" &&
            (pendingJobs.includes(j.id) ||
              jobs.some((old) => old.id === j.id && old.status !== "complete")),
        );
        const completed = await Promise.all(
          completedSummaries.map((j) => api<Job>("jobs/" + j.id)),
        );
        if (cancelled) return;
        const failed = next.find(
          (j) =>
            j.status === "failed" &&
            (pendingJobs.includes(j.id) ||
              jobs.some((old) => old.id === j.id && old.status !== "failed")),
        );
        setJobs(next);
        setPendingJobs((ids) =>
          ids.filter(
            (id) =>
              !next.some(
                (j) =>
                  j.id === id &&
                  ["complete", "failed", "cancelled"].includes(j.status),
              ),
          ),
        );
        if (failed) setError(failed.error || "The operation failed.");
        for (const j of completed) {
          const origin = jobTools.current.get(j.id);
          if (origin) setResult(j.result, origin);
          jobTools.current.delete(j.id);
          if (j.operation === "backtest") setSimulationResult(j.result);
          if (j.operation === "train") setTrainingResult(j.result);
        }
        if (completed.length || failed) await refresh();
      } catch (e) {
        if (!cancelled)
          setError(e instanceof Error ? e.message : "Connection lost");
      } finally {
        polling = false;
      }
    }, 1000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [user, jobs, pendingJobs, refresh]);
  async function refreshWorkspace() {
    setError("");
    setBusy(true);
    try {
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Workspace could not refresh.");
    } finally {
      setBusy(false);
    }
  }
  async function act(action: () => Promise<unknown>) {
    setError("");
    setBusy(true);
    try {
      const value = await action();
      const submitted = record(value);
      if (
        typeof submitted.operation === "string" &&
        typeof submitted.id === "string"
      ) {
        ownJobs.current.add(text(submitted.id));
        if (section) jobTools.current.set(submitted.id, section);
        setPendingJobs((ids) => [...new Set([...ids, text(submitted.id)])]);
        setJobs((existing) => [
          ...existing.filter((j) => j.id !== submitted.id),
          value as Job,
        ]);
        setResult(null);
      } else {
        setResult(value);
      }
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Operation failed");
    } finally {
      setBusy(false);
    }
  }
  async function submit(path: string, body: unknown) {
    return act(() => api(path, body));
  }
  function form(action: (data: FormData) => Promise<unknown>) {
    return (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      void act(() => action(data));
    };
  }
  const portfolio = portfolios.find((p) => p.id === selectedPortfolio),
    dataset = datasets.find((d) => d.id === selectedDataset);
  const datasetOptions = datasets.map((d) => ({ value: d.id, label: d.name }));
  const strategyOptions = strategies.map((s) => ({
    value: s.id,
    label: s.name,
  }));
  const equalWeights = Object.fromEntries(
    (Object.keys(portfolio?.balance.holdings || {}).length
      ? Object.keys(portfolio!.balance.holdings)
      : dataset?.symbols || []
    ).map((s, _, a) => [s, 1 / a.length]),
  );
  const active = jobs
    .filter((j) => j.status === "queued" || j.status === "running")
    .map((j) => liveJobs[j.id] || j);
  const watchIds = jobs
    .filter((j) => j.status === "running" || j.status === "queued")
    .map((j) => j.id)
    .sort()
    .join(",");
  useEffect(() => {
    if (!user || !watchIds) return;
    const streams = watchIds.split(",").map((id) => {
      const stream = new EventSource(
        "/api/jobs/" + id + "/events?include_results=false",
      );
      stream.onmessage = (event) => {
        try {
          const job = JSON.parse(event.data) as Job;
          setLiveJobs((old) => ({ ...old, [id]: job }));
          if (["complete", "failed", "cancelled"].includes(job.status))
            stream.close();
        } catch {
          stream.close();
        }
      };
      return stream;
    });
    return () => streams.forEach((stream) => stream.close());
  }, [user, watchIds]);
  const jobsLive = jobs.map((j) =>
    j.status === "queued" || j.status === "running" ? liveJobs[j.id] || j : j,
  );
  const addJob = useCallback((job: Job) => {
    ownJobs.current.add(job.id);
    setJobs((old) => [...old.filter((x) => x.id !== job.id), job]);
    setPendingJobs((ids) => [...new Set([...ids, job.id])]);
  }, []);
  const agent = useAgentState({
    user,
    jobs: jobsLive,
    addJob,
    portfolio: selectedPortfolio,
    dataset: selectedDataset,
    useRag,
    isOwnJob,
    onSent: () => {
      if (surface !== "today" || section !== null) go("today");
    },
  });
  const arrivals = useArrivals({
    user,
    newestId: agent.entries.reduce((m, e) => Math.max(m, e.id), 0),
    entries: agent.entries,
    onToday: surface === "today",
  });
  const toolJobs = active.filter(
    (job) =>
      job.operation !== "chat" &&
      (jobTools.current.get(job.id) === section ||
        (section === "backtest" && job.operation === "backtest") ||
        (section === "train" && job.operation === "train")),
  );
  const trainingJob = active.find((j) => j.operation === "train");
  const backtestJob = active.find((j) => j.operation === "backtest");
  useEffect(() => {
    if ((section === "train" || section === "models") && trainingJob)
      trainingResultsRef.current?.scrollIntoView({
        block: "start",
        behavior: "smooth",
      });
  }, [section, trainingJob?.id]);
  const lastTest = backtests.at(-1);
  async function fileChange(
    path: string,
    file: File | undefined,
    options?: object,
  ) {
    if (file) await act(() => upload(path, file, options));
  }
  async function connectSandbox() {
    return act(async () => {
      const value = await api<{ link_token: string }>(
        "cashflow/plaid/link-token",
        {},
      );
      if (!window.Plaid)
        await new Promise<void>((resolve, reject) => {
          const script = document.createElement("script");
          script.src =
            "https://cdn.plaid.com/link/v2/stable/link-initialize.js";
          script.onload = () => resolve();
          script.onerror = () => reject(new Error("Plaid Link could not load"));
          document.head.appendChild(script);
        });
      return new Promise((resolve) => {
        const handler = window.Plaid!.create({
          token: value.link_token,
          onSuccess: (token) => {
            void api<{ item_id: string }>("cashflow/plaid/exchange", {
              public_token: token,
            })
              .then((item) =>
                api("cashflow/plaid/" + item.item_id + "/sync", {}),
              )
              .then(resolve)
              .catch((e) => {
                setError(
                  e instanceof Error ? e.message : "Sandbox sync failed",
                );
                resolve(null);
              })
              .finally(() => handler.destroy());
          },
          onExit: () => {
            handler.destroy();
            resolve(null);
          },
        });
        handler.open();
      });
    });
  }
  async function changeContext(
    field: "portfolio_id" | "dataset_id" | "use_rag",
    value: string | boolean,
  ) {
    try {
      await api("companion/context", { [field]: value }, "PUT");
      if (field === "portfolio_id") setPortfolio(String(value));
      if (field === "dataset_id") setDataset(String(value));
      if (field === "use_rag") setUseRag(Boolean(value));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Context could not be saved.");
    }
  }
  /** Opens a tool on its own page, at `#tools/<id>`. */
  function openTool(next: ToolId, preset?: WatchPreset) {
    if (section === null) setToolOrigin(surface);
    setToolPreset(preset);
    setToolFocusTick((n) => n + 1);
    if (next === "risk") setAllocationMode(false);
    setError("");
    go("tools", next);
  }
  /** Leaves the open tool, returning to the screen it was opened from. */
  function closeTool() {
    setError("");
    go(toolOrigin);
  }
  function selectSection(next: ToolId | null) {
    if (next) openTool(next);
    else closeTool();
  }
  async function signIn(data: FormData) {
    setBusy(true);
    setError("");
    try {
      const v = await api<{ username: string }>("auth/login", {
        username: get(data, "username"),
        password: get(data, "password"),
      });
      await refresh();
      setUser(v.username);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  }
  async function signOut() {
    setBusy(true);
    setError("");
    try {
      await api("auth/logout", {});
      setUser(null);
      go("today");
      setToolResults({});
      jobTools.current.clear();
      ownJobs.current.clear();
      setSimulationResult(null);
      setTrainingResult(null);
      setJobs([]);
      setPendingJobs([]);
      setLiveJobs({});
      setPortfolio("");
      setDataset("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Sign-out failed.");
    } finally {
      setBusy(false);
    }
  }
  return {
    user,
    checking,
    section,
    surface,
    moves,
    toolFocusTick,
    toolPreset,
    toolOrigin,
    go,
    openTool,
    closeTool,
    jobsLive,
    agent,
    arrivals,
    isOwnJob,
    portfolios,
    datasets,
    strategies,
    backtests,
    papers,
    signals,
    models,
    documents,
    reports,
    jobs,
    cashbook,
    health,
    error,
    setError,
    result,
    setResult,
    busy,
    selectedPortfolio,
    selectedDataset,
    allocationMode,
    setAllocationMode,
    simulationResult,
    setSimulationResult,
    simulationResultsRef,
    useRag,
    trainingResult,
    setTrainingResult,
    trainingResultsRef,
    liveJobs,
    setJobs,
    setPendingJobs,
    preferences,
    savingTheme,
    toggleTheme,
    refresh,
    refreshWorkspace,
    submit,
    form,
    fileChange,
    connectSandbox,
    changeContext,
    selectSection,
    navigate,
    signIn,
    signOut,
    portfolio,
    dataset,
    datasetOptions,
    strategyOptions,
    equalWeights,
    active,
    toolJobs,
    trainingJob,
    backtestJob,
    lastTest,
  };
}

export type WorkspaceState = ReturnType<typeof useWorkspaceState>;
const WorkspaceContext = createContext<WorkspaceState | null>(null);

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const value = useWorkspaceState();
  return (
    <WorkspaceContext.Provider value={value}>
      {children}
    </WorkspaceContext.Provider>
  );
}

export function useWorkspace(): WorkspaceState {
  const value = useContext(WorkspaceContext);
  if (!value)
    throw new Error("useWorkspace must be used inside a <WorkspaceProvider>.");
  return value;
}
