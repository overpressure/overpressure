// SPDX-License-Identifier: Unlicense
// The engine's messages (python -m overpressure serve --json; docs/reference/engine-protocol.md, "The app's server").

/** The protocol's major version this front end speaks: a newer major is refused. */
export const PROTOCOL_MAJOR = 1;

export type Appearance = "system" | "light" | "dark";

export interface Hello {
  protocol: string;
  version: string;
  platform: string;
  demo: boolean;
  /** A first start: the first setup (an earlier overpressure's data) follows the disclaimer. */
  first_setup: boolean;
  disclaimer: { title: string; text: string; accept: string; due: boolean; accepted: boolean };
}

/** A newer overpressure release that carries the app (app_update). */
export interface AppUpdate {
  version: string;
  /** As the app's bundle spells it: what its core installs. */
  semver: string;
  words: string;
  /** Its updater manifest; "" in the demo, where nothing downloads. */
  manifest: string;
  page: string;
  notes: string;
}

/** The owner's settings (settings.json in the data folder) and where they are kept. */
export interface Settings {
  appearance: Appearance;
  disclaimer_every_start: boolean;
  disclaimer_seen: string;
  /** The app update the owner skipped: its dialog no longer opens by itself (Settings' About still offers it). */
  update_skipped: string;
  /** The owner's own public key (.pub), enrolled on the installed system besides this computer's; "" for none. */
  ssh_public_key: string;
  /** Where the owner's own private key is (its location only, never the key): it reaches a headset another
   *  computer installed; "" for none. */
  ssh_private_key: string;
  /** The Wi-Fi the owner keeps for their headsets: its name, and whether its password is kept (never sent). */
  wifi_ssid: string;
  wifi_saved: boolean;
  /** The folder overpressure keeps its data in. */
  folder: string;
}

export interface Workflow {
  key: string;
  title: string;
  summary: string;
  erases: boolean;
  changes: boolean;
  /** Why it cannot run now, or "". */
  problem: string;
}

export interface HeadsetEntry {
  codename: string;
  name: string;
  soc: string;
  year: number;
  repository: string;
  /** In development: listed, nothing to download yet. */
  development: boolean;
  /** What is downloaded, in words ("release 2026.11.0b0", "development checkout"), or "". */
  downloaded: string;
  /** A Git clone: updated with git, never replaced by a download. */
  checkout: boolean;
  channel: string;
  /** The branch a preview is of (main, or a developer's); "" for a release. */
  branch: string;
  /** The downloaded support's commit, short; "" when unknown. */
  commit?: string;
  pinned: boolean;
  refused: string;
  workflows: Workflow[];
  has_steps: boolean;
  /** It looks at itself on USB (assess): its page asks for the headset first. */
  assesses: boolean;
}

/** The states a look at the headset finds (overpressure.headset.STATES). */
export type HeadsetState = "absent" | "maker" | "overpressure" | "bootloader" | "maker-recovery" | "edl" | "unknown";

/** What a look at the plugged-in headset found, without changing it. */
export interface Found {
  /** "" when the headset cannot look at itself (assesses false). */
  state: HeadsetState | "";
  system: string;
  version: string;
  facts: [string, string][];
  /** The workflows that fit, the recommended one first; none when nothing fits as it is (note says why). */
  workflows: string[];
  note: string;
  assesses: boolean;
}

export interface Release {
  version: string;
  prerelease: boolean;
  /** Why this overpressure cannot run it, or "". */
  problem: string;
}

export interface Releases {
  releases: Release[];
  /** In development: no releases yet, only previews of its branches. */
  development?: boolean;
  /** Its repository's branches, main first: a preview of one is a developer's download. */
  branches?: string[];
  record: { tag?: string | null; channel?: string | null; pinned?: boolean | null; branch?: string | null };
}

export type TaskStatus = "pending" | "running" | "done" | "skipped" | "failed";

/** A part of a task: its share of the task's bar, by its estimate (the window shows the task as one). */
export interface PlanPart {
  title: string;
  estimate: string;
  share: number;
}

export interface PlanTask {
  id: string;
  title: string;
  estimate: string;
  seconds: number | null;
  writes: boolean;
  /** Its parts in order; none for a task of one piece (and from an engine before 1.16). */
  parts?: PlanPart[];
}

export interface PlanStage {
  id: string;
  title: string;
  summary: string;
  tasks: PlanTask[];
}

/** A plan as an earlier run left it (the plan request). */
export interface RecordedStage extends PlanStage {
  tasks: (PlanTask & { status: TaskStatus })[];
}

/** How the last run of a workflow ended, and when (UTC, ISO 8601); "running": it was cut off. */
export interface Earlier {
  status: "done" | "failed" | "stopped" | "running";
  at: string;
  task?: string | null;
  error?: string;
  where?: string;
  offer?: string;
}

/** The plan request's answer. */
export interface PlanAnswer {
  stages: RecordedStage[];
  earlier: Earlier | null;
  /** What the workflow asks before it starts (protocol 0.12). */
  questions?: Question[];
}

/** A question answered before a workflow starts: a consent, a form, or something to do first. */
export interface Question {
  id: string;
  kind: "confirm" | "action" | "form";
  title: string;
  text: string;
  fields: AskField[];
  accept: string;
  decline: string;
  /** A consent's sentence the start button agrees to ("I agree that …"); "" for the app's own words. */
  consent?: string;
}

/** The owner's answers to a workflow's questions: a field left null takes what the owner keeps for it. */
export type Answers = Record<string, { accepted: boolean; values: Record<string, string | null> }>;

export interface FinishedPage {
  title: string;
  text: string;
  actions: { label: string; workflow: string; step: string }[];
}

/** One backup on this computer: its folder's name, its size, when it was finished here (seconds). */
export interface KeptBackup {
  name: string;
  size: number;
  made: number;
  /** Of the headset this computer knows; another headset's is never the way back. */
  ours: boolean;
  /** The way back: the backup a restore writes. */
  active: boolean;
}

export interface Backup {
  supported: boolean;
  present: boolean;
  folder: string;
  /** Every backup beside the way back, the newest first (protocol 0.11). */
  backups: KeptBackup[];
}

export interface Param {
  name: string;
  label: string;
  kind: "text" | "path" | "choice" | "flag";
  choices: string[];
  help: string;
  value: string;
  /** What Browse picks: "file", "folder", or "" for none. */
  browse: "file" | "folder" | "";
}

export interface StepInfo {
  key: string;
  title: string;
  /** The dependency checks rather than a step. */
  checks: boolean;
  help?: string;
  writes?: boolean;
  linux_root?: boolean;
  params?: Param[];
}

export interface StepGroup {
  group: string;
  steps: StepInfo[];
}

export interface Check {
  name: string;
  needed_for: string;
  status: "ok" | "missing" | "optional" | "warning";
  detail: string;
  fix: string;
}

export interface AskField {
  name: string;
  label: string;
  secret: boolean;
  optional: boolean;
  /** The owner's setting that fills it in: wifi_ssid, wifi_password, ssh_public_key; "" for none. */
  setting?: string;
  /** What the owner keeps for it (a question before the start): never a secret's value. */
  value?: string;
  /** A secret the owner keeps: left empty, the start fills it in. */
  saved?: boolean;
  /** A yes or no, a checkbox: "1" ticked, "" not (always optional). */
  choice?: boolean;
  /** A file's location, typed or chosen with a file dialog (never the file's content). */
  path?: boolean;
  /** One of these, shown as cards: its answer is the chosen one's value, the first available one at first. */
  options?: AskOption[];
}

/** One answer of a field that takes one of several (AskField.options): a system to install, say. */
export interface AskOption {
  value: string;
  label: string;
  /** What it is, in a sentence or two. */
  text: string;
  /** It may be chosen; one that may not is shown with its note. */
  available: boolean;
  note: string;
  /** Fields shown while it is chosen; their answers join the form's, needed only while it is chosen. */
  fields?: AskField[];
}

/** A run's event: install --json's events with the run's id, then exited. */
export type RunEvent = { run: string; time?: number } & (
  | { event: "plan"; headset: { codename: string; name: string }; workflow: string; stages: PlanStage[] }
  | { event: "task"; stage: string; task: string; status: TaskStatus }
  | {
      event: "progress";
      task: string;
      /** How far the task is; in a task of parts across them all, never going back. */
      fraction: number | null;
      text: string;
      /** A task of parts: the part under way (from 0) and how far it is (null: unknown). */
      part?: number;
      part_fraction?: number | null;
    }
  | { event: "log"; task: string; line: string }
  | { event: "note"; task: string; level: "info" | "warning"; text: string }
  | { event: "instruct"; id: string; task: string; title?: string; text?: string; done?: boolean }
  | {
      event: "ask";
      id: string;
      kind: "confirm" | "action" | "form";
      title: string;
      text: string;
      fields?: AskField[];
      accept: string;
      decline: string;
    }
  | {
      event: "finished";
      status: "done" | "failed" | "stopped";
      task: string | null;
      error?: string;
      where?: string;
      offer?: string;
    }
  | { event: "output"; line: string }
  | { event: "exited"; code: number }
);

export type JobKind = "download" | "export" | "import" | "use" | "logs" | "step" | "carry";

/** A carry job's line naming what came over. */
export const BROUGHT = "brought: ";

/** A job's event: a download, the backup's export or import, the logs, a step. */
export type JobEvent = { job: string } & (
  | { event: "job-line"; line: string }
  | { event: "job-progress"; fraction: number | null; text: string }
  | { event: "job-ended"; kind: JobKind; code: number; error: string }
);

/** The engine's process has ended (the app's core or the dev bridge says so): the app has to start again. */
export type EngineEnded = { event: "engine-ended"; run: "" };

export type Answer = { id: number | null; result: unknown } | { id: number | null; error: string };
export type EngineEvent = RunEvent | JobEvent;
export type Message = Answer | EngineEvent | EngineEnded;
