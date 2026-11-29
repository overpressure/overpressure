// SPDX-License-Identifier: Unlicense
// A run as its events tell it: the plan's stages and tasks, their states, notes, the pending ask, the log,
// how far the whole run is and how long it still takes. No timers: progress moves only with what the engine
// reports.
import type { PlanStage, PlanTask, RunEvent, TaskStatus } from "./protocol";

/** The details view keeps the last lines only. */
export const LOG_LINES = 5000;

export interface TaskState extends PlanTask {
  status: TaskStatus;
  /** The last progress event's fraction; null while unknown. */
  fraction: number | null;
  progress: string;
  /** A task of parts: the part under way (from 0), and how far it is (null: unknown). */
  part: number;
  partFraction: number | null;
}

export interface StageState extends Omit<PlanStage, "tasks"> {
  tasks: TaskState[];
}

export type Ask = Extract<RunEvent, { event: "ask" }>;
export type Finished = Extract<RunEvent, { event: "finished" }>;

export interface RunState {
  run: string;
  workflow: string;
  headset: string;
  stages: StageState[];
  notes: { task: string; level: "info" | "warning"; text: string }[];
  ask: Ask | null;
  /** Something the owner does with the headset now, whose end the run sees by itself: no answer needed. */
  instruct: { id: string; title: string; text: string } | null;
  log: string[];
  /** When the run started (ms since the epoch: its plan event's time, else when this app saw it); null before. */
  started: number | null;
  finished: Finished | null;
  exited: boolean;
}

export function initial(run: string): RunState {
  return {
    run,
    workflow: "",
    headset: "",
    stages: [],
    notes: [],
    ask: null,
    instruct: null,
    log: [],
    started: null,
    finished: null,
    exited: false,
  };
}

function findTask(state: RunState, id: string): TaskState | undefined {
  for (const stage of state.stages) {
    const task = stage.tasks.find((t) => t.id === id);
    if (task) return task;
  }
  return undefined;
}

/** The event's time (the engine's, seconds; since 1.16) as ms, else now. */
function eventTime(event: { time?: number }): number {
  return typeof event.time === "number" ? event.time * 1000 : Date.now();
}

/** A log line's time of day, as the owner's clock shows it: "21:04:07". */
export function clock(ms: number): string {
  return new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

function addLog(state: RunState, line: string, at: number): void {
  state.log.push(`${clock(at)}  ${line}`);
  if (state.log.length > LOG_LINES) state.log.splice(0, state.log.length - LOG_LINES);
}

/** Apply one of the run's events to STATE (in place); events of another run are ignored. */
export function apply(state: RunState, event: RunEvent): void {
  if (event.run !== state.run) return;
  switch (event.event) {
    case "plan":
      state.started = eventTime(event);
      state.workflow = event.workflow;
      state.headset = event.headset.name;
      state.stages = event.stages.map((s) => ({
        ...s,
        tasks: s.tasks.map((t) => ({
          ...t,
          status: "pending",
          fraction: null,
          progress: "",
          part: 0,
          partFraction: null,
        })),
      }));
      break;
    case "task": {
      const task = findTask(state, event.task);
      if (task) {
        task.status = event.status;
        if (event.status !== "running") task.fraction = null;
        if (event.status === "running") {
          task.progress = "";
          task.part = 0;
          task.partFraction = null;
        }
      }
      break;
    }
    case "progress": {
      const task = findTask(state, event.task);
      if (task) {
        task.fraction = event.fraction;
        task.progress = event.text;
        if (event.part !== undefined) {
          task.part = event.part;
          task.partFraction = event.part_fraction ?? null;
        }
      }
      break;
    }
    case "log":
      addLog(state, event.line, eventTime(event));
      break;
    case "output":
      addLog(state, event.line, eventTime(event));
      break;
    case "note":
      state.notes.push({ task: event.task, level: event.level, text: event.text });
      break;
    case "ask":
      state.ask = event;
      break;
    case "instruct":
      state.instruct = event.done ? null : { id: event.id, title: event.title ?? "", text: event.text ?? "" };
      break;
    case "finished":
      state.ask = null;
      state.instruct = null;
      state.finished = event;
      break;
    case "exited":
      state.exited = true;
      break;
  }
}

const FINISHED: TaskStatus[] = ["done", "skipped"];

/** A stage's share done, 0 to 1: its tasks weigh the same; a running one counts its reported fraction. */
export function stageFraction(stage: StageState): number {
  if (stage.tasks.length === 0) return 0;
  let done = 0;
  for (const task of stage.tasks) {
    if (FINISHED.includes(task.status)) done += 1;
    else if (task.status === "running" && task.fraction !== null) done += Math.min(Math.max(task.fraction, 0), 1);
  }
  return done / stage.tasks.length;
}

export type StageStatus = "pending" | "active" | "done" | "failed";

/** A stage's status from its tasks' (a run's, or as an earlier run left them). */
export function stageStatus(stage: { tasks: { status: TaskStatus }[] }): StageStatus {
  const states = stage.tasks.map((t) => t.status);
  if (states.includes("failed")) return "failed";
  if (states.length > 0 && states.every((s) => FINISHED.includes(s))) return "done";
  if (states.some((s) => s !== "pending")) return "active";
  return "pending";
}

export interface Overall {
  /** The whole run's share done, 0 to 1: each stage an equal part of it. */
  fraction: number;
  /** The stage the run is in: the first not done (the last when all are). */
  stage: number;
  task: TaskState | undefined;
}

export function overall(state: RunState): Overall {
  const count = state.stages.length;
  if (count === 0) return { fraction: 0, stage: 0, task: undefined };
  const fraction = state.stages.reduce((sum, s) => sum + stageFraction(s), 0) / count;
  let stage = state.stages.findIndex((s) => stageStatus(s) !== "done");
  if (stage < 0) stage = count - 1;
  const tasks = state.stages[stage]?.tasks ?? [];
  const task =
    tasks.find((t) => t.status === "running" || t.status === "failed") ??
    tasks.find((t) => !FINISHED.includes(t.status));
  return { fraction, stage, task };
}

/** How long what is left takes, by the plan's estimates: seconds, and whether a task without one makes it more. */
/** The time left, from the plan's estimates. */
export interface Left {
  seconds: number;
}

/** A stage's time left: its tasks' estimates, a running one by what of it is left. A task without an estimate (a
 *  question, a short check) takes no time worth telling. */
export function stageLeft(stage: StageState): Left {
  let seconds = 0;
  for (const task of stage.tasks) {
    if (FINISHED.includes(task.status) || task.seconds === null) continue;
    const share = task.status === "running" && task.fraction !== null ? 1 - Math.min(Math.max(task.fraction, 0), 1) : 1;
    seconds += task.seconds * share;
  }
  return { seconds };
}

/** The run's time left: its stages'. */
export function runLeft(state: RunState): Left {
  return { seconds: state.stages.map(stageLeft).reduce((sum, left) => sum + left.seconds, 0) };
}

/** When something happened, in words: "today at 14:02", "yesterday at 09:15", "on 3 November at 18:40". */
export function when(at: string, now: Date = new Date()): string {
  const then = new Date(at);
  if (Number.isNaN(then.getTime())) return "";
  const time = then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(now) - day(then)) / 86_400_000);
  if (days === 0) return `today at ${time}`;
  if (days === 1) return `yesterday at ${time}`;
  const date = then.toLocaleDateString([], {
    day: "numeric",
    month: "long",
    ...(then.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }),
  });
  return `on ${date} at ${time}`;
}

/** A time in words: "under a minute", "about 6 min", "about 1 h 20 min"; "" for nothing known. */
/** How long a run has been going, as a clock: "4:07", "1:02:33". */
export function elapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

export function duration(left: Left): string {
  const { seconds } = left;
  if (seconds <= 0) return "";
  const about = "about";
  if (seconds < 60) return "under a minute";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${about} ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return `${about} ${hours} h${rest ? ` ${rest} min` : ""}`;
}
