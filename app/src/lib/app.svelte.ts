// SPDX-License-Identifier: Unlicense
// What the whole window shares: the engine, the headsets, the page, the run and the jobs. A run or a job keeps
// going while the pages change; events of one whose id is not known yet wait until it is.
import { connect, type Client } from "./bridge";
import { applyJob, newJob, type JobState } from "./job";
import {
  PROTOCOL_MAJOR,
  type Appearance,
  type AppUpdate,
  type EngineEvent,
  type Found,
  type HeadsetEntry,
  type Hello,
  type Earlier,
  type JobKind,
  type PlanAnswer,
  type Question,
  type Answers,
  type RecordedStage,
  type Settings,
} from "./protocol";
import { apply, initial, type RunState } from "./run";

export type Page = "loading" | "welcome" | "setup" | "library" | "headset" | "run" | "advanced" | "settings";

/** A workflow chosen, before it runs: its plan as the last run left it, and how that run ended. */
export interface Ready {
  codename: string;
  workflow: string;
  title: string;
  stages: RecordedStage[];
  earlier: Earlier | null;
  /** What it asks before it starts, answered on the ready page. */
  questions: Question[];
}

/** An earlier overpressure's data to bring over: a folder found (from, question), or the app asking for one (ask). */
export interface CarryOffer {
  from: string;
  question: string;
  ask?: boolean;
}

export class AppState {
  client = $state.raw<Client>();
  hello = $state<Hello>();
  settings = $state<Settings>();
  headsets = $state<HeadsetEntry[]>([]);
  /** Newer releases by codename. */
  updates = $state<Record<string, string>>({});
  /** A newer overpressure with the app in it, and whether this app installs it itself (else: its page). */
  appUpdate = $state<{ update: AppUpdate; installs: boolean } | null>(null);
  /** The update's dialog is open. */
  updateOpen = $state(false);
  /** A look for a newer overpressure is under way; when the last one ended (null: none yet). */
  appUpdateChecking = $state(false);
  appUpdateChecked = $state<Date | null>(null);
  page = $state<Page>("loading");
  codename = $state("");
  /** The step Advanced mode opens at ("" for the checks). */
  step = $state("");
  run = $state<RunState | null>(null);
  jobs = $state<Record<string, JobState>>({});
  /** The job under way, or the last one, by id. */
  job = $state<string | null>(null);
  /** The page the Settings page came from. */
  settingsFrom = $state<Page>("library");
  /** The workflow the run page shows before it runs. */
  ready = $state<Ready | null>(null);
  /** The last look at each headset on USB, by codename. */
  looks = $state<Record<string, Found>>({});
  problem = $state("");
  /** A short message at the bottom of the window: a confirmation ("Copied"), never an error. */
  notice = $state("");
  /** An error or a warning the owner has to see: a dialog with OK (AlertDialog). */
  alert = $state<{ title: string; text: string } | null>(null);
  /** What the app waits for now, in words (the status bar's spinner); "" for nothing. */
  busy = $state("");
  private early: EngineEvent[] = [];
  /** The answers each workflow started with, in memory only: Retry and Start again take them again. */
  private answered: Record<string, Answers> = {};
  private noticeTimer: ReturnType<typeof setTimeout> | undefined;

  headset = $derived(this.headsets.find((h) => h.codename === this.codename));
  running = $derived(this.run !== null && this.run.finished === null);
  jobRunning = $derived(this.job !== null && this.jobs[this.job]?.code === null);
  /** The newer overpressure is the one the owner skipped: no dialog or badge for it, only Settings' About. */
  appUpdateSkipped = $derived(
    this.appUpdate !== null && this.settings?.update_skipped === this.appUpdate.update.version,
  );

  async start(): Promise<void> {
    try {
      const client = await connect();
      this.client = client;
      client.onEnded = () => (this.problem = "The engine has ended. Close overpressure and start it again.");
      client.onEvent((event) => this.receive(event));
      const hello = await client.request<Hello>("hello");
      this.hello = hello;
      if (Number(hello.protocol.split(".")[0]) > PROTOCOL_MAJOR) {
        this.problem = `This app is older than its engine (protocol ${hello.protocol}): update the app.`;
        return;
      }
      this.settings = await client.request<Settings>("settings");
      await this.refresh();
      if (hello.disclaimer.due) this.page = "welcome";
      else await this.accept(this.settings.disclaimer_every_start);
    } catch (error) {
      this.problem = error instanceof Error ? error.message : String(error);
    }
  }

  private receive(event: EngineEvent): void {
    if ("run" in event) {
      if (this.run && event.run === this.run.run) apply(this.run, event);
      else this.early.push(event);
      if (event.event === "exited") void this.refresh(); // a run changes what the workflows can do
      return;
    }
    const job = this.jobs[event.job];
    if (job) applyJob(job, event);
    else this.early.push(event);
    if (event.event === "job-ended") {
      void this.refresh();
      if (event.kind === "download") void this.checkUpdates();
    }
  }

  /** The engine's client: there once start() has connected. */
  get engine(): Client {
    if (!this.client) throw new Error("not connected");
    return this.client;
  }

  async refresh(): Promise<void> {
    this.headsets = (await this.engine.request<{ headsets: HeadsetEntry[] }>("headsets")).headsets;
  }

  async checkUpdates(): Promise<void> {
    try {
      this.updates = (await this.engine.request<{ updates: Record<string, string> }>("updates")).updates;
    } catch {
      this.updates = {}; // offline: none known
    }
  }

  /** Look for a newer overpressure. At the start (start) its dialog opens by itself, unless the owner skipped that
   *  version or the first setup is under way; from the menu (menu) it opens whatever they skipped, and says when
   *  there is none; Settings' About (about) shows what it found in place. */
  async checkAppUpdate(from: "start" | "menu" | "about" = "start"): Promise<void> {
    if (from === "menu") this.busy = "Checking for updates…";
    this.appUpdateChecking = true;
    try {
      const found = await this.engine.request<{ update: AppUpdate | null; installs: boolean }>("app_update");
      this.appUpdate = found.update ? { update: found.update, installs: found.installs } : null;
    } catch {
      this.appUpdate = null; // offline: none known
    } finally {
      if (from === "menu") this.busy = "";
      this.appUpdateChecking = false;
      this.appUpdateChecked = new Date();
    }
    if (from === "menu") {
      if (this.appUpdate) this.updateOpen = true;
      else this.say("overpressure is up to date.");
    } else if (from === "start" && this.appUpdate && !this.appUpdateSkipped) {
      if (this.page !== "welcome" && this.page !== "setup" && !this.running) this.updateOpen = true;
    }
  }

  /** Skip the app update on offer: its dialog and the header's badge no longer show for it, until a newer one. */
  async skipAppUpdate(): Promise<void> {
    if (!this.appUpdate) return;
    try {
      await this.setSettings({ update_skipped: this.appUpdate.update.version });
    } catch (error) {
      this.fail(error, "The update was not skipped");
      return;
    }
    this.updateOpen = false;
    this.say("Skipped. Settings › About still offers it.");
  }

  async accept(everyStart: boolean): Promise<void> {
    this.settings = await this.engine.request<Settings>("accept_disclaimer", { every_start: everyStart });
    this.page = this.hello?.first_setup ? "setup" : "library";
    void this.checkUpdates();
    void this.checkAppUpdate();
  }

  /** The first setup is done (brought over, or started fresh): the headsets, which may have come with it. */
  finishSetup(): void {
    if (this.hello) this.hello.first_setup = false;
    this.page = "library";
    void this.refresh();
    void this.checkUpdates();
  }

  async setAppearance(appearance: Appearance): Promise<void> {
    await this.setSettings({ appearance });
  }

  /** Change some of the owner's settings; the engine's refusal (a file that is no public key) is thrown.
   *  wifi_password is kept protected ("" forgets it); ssh_public_key_line keeps a pasted key as the owner's. */
  async setSettings(
    fields: Partial<Omit<Settings, "folder" | "disclaimer_seen" | "wifi_saved">> & {
      wifi_password?: string;
      ssh_public_key_line?: string;
    },
  ): Promise<void> {
    this.settings = await this.engine.request<Settings>("set_settings", fields);
  }

  /** Open the Settings page; Back returns to the page it came from. */
  openSettings(): void {
    if (this.page !== "settings") this.settingsFrom = this.page;
    this.page = "settings";
  }

  /** Show ERROR (or a text) in a dialog the owner closes with OK. */
  fail(error: unknown, title = "That did not work"): void {
    this.alert = { title, text: error instanceof Error ? error.message : String(error) };
  }

  say(text: string): void {
    this.notice = text;
    clearTimeout(this.noticeTimer);
    this.noticeTimer = setTimeout(() => (this.notice = ""), 4000);
  }

  open(codename: string): void {
    this.codename = codename;
    this.page = "headset";
  }

  openAdvanced(step = ""): void {
    this.step = step;
    this.page = "advanced";
  }

  /** Look at CODENAME's headset on USB without changing it (FIRST: the page has just opened); null when refused. */
  async look(codename: string, first = false): Promise<Found | null> {
    try {
      const found = await this.engine.request<Found>("assess", { codename, first });
      this.looks[codename] = found;
      return found;
    } catch {
      return null; // a run or a job has the headset: the last look stands
    }
  }

  /** Start a job with REQUEST; return its state, which its events keep up to date. */
  async startJob(kind: JobKind, request: string, fields: Record<string, unknown>): Promise<JobState> {
    const { job: id } = await this.engine.request<{ job: string }>(request, fields);
    const job = newJob(id, kind, String(fields.codename ?? ""));
    for (const event of this.early.splice(0)) {
      if ("job" in event) applyJob(job, event);
    }
    this.jobs[id] = job;
    this.job = id;
    return this.jobs[id] as JobState;
  }

  /** Choose WORKFLOW of the open headset. One that changes the headset, or that ran before, opens the run page
   *  ready to start: what it does, how the last run ended, Continue or run a stage again. Another starts at once. */
  async choose(workflow: string): Promise<void> {
    const headset = this.headset;
    if (!headset || this.running || this.jobRunning || this.busy) return;
    const chosen = headset.workflows.find((w) => w.key === workflow);
    const title = chosen?.title ?? workflow;
    this.busy = `Preparing ${title}…`;
    try {
      const { stages, earlier, questions } = await this.engine.request<PlanAnswer>("plan", {
        codename: headset.codename,
        workflow,
      });
      const begun = stages.some((s) => s.tasks.some((t) => t.status !== "pending"));
      if (begun || earlier || chosen?.changes || questions?.length) {
        this.run = null;
        this.ready = {
          codename: headset.codename,
          workflow,
          title,
          stages,
          earlier: earlier ?? null,
          questions: questions ?? [],
        };
        this.page = "run";
      } else await this.begin(workflow);
    } catch (error) {
      this.fail(error);
    } finally {
      this.busy = "";
    }
  }

  /** Start WORKFLOW of the open headset, from RESTART (a stage) when given, with ANSWERS to its questions (the
   *  ones it started with last, in this app's session, when none are given: Retry, Start again). */
  async begin(workflow: string, restart = "", answers?: Answers): Promise<void> {
    const headset = this.headset;
    if (!headset) return;
    const key = `${headset.codename}/${workflow}`;
    if (answers) this.answered[key] = answers;
    else answers = this.answered[key];
    this.ready = null;
    try {
      const { run: id } = await this.engine.request<{ run: string }>("start", {
        codename: headset.codename,
        workflow,
        ...(restart ? { restart } : {}),
        ...(answers ? { answers } : {}),
      });
      const state = initial(id);
      for (const event of this.early.splice(0)) {
        if ("run" in event) apply(state, event);
      }
      this.run = state;
      this.page = "run";
    } catch (error) {
      this.fail(error);
    }
  }

  /** Run WORKFLOW again after it failed or stopped: with the answers it started with, else through its ready page,
   *  where its questions are answered first. */
  async again(workflow: string): Promise<void> {
    const headset = this.headset;
    if (headset && this.answered[`${headset.codename}/${workflow}`]) await this.begin(workflow);
    else await this.choose(workflow);
  }

  /** Leave the run's page for TO (the headset's page by default): a finished run is closed, a running one goes on. */
  leaveRun(to: "headset" | "library" = "headset"): void {
    if (this.run && !this.running) this.run = null;
    this.ready = null;
    this.page = to === "headset" && this.headset ? "headset" : "library";
  }
}

export const app = new AppState();
