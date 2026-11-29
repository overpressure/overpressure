<!-- SPDX-License-Identifier: Unlicense -->
<!-- A workflow chosen, before it runs: its preparation in one card (Prepare): what it asks, where it starts when an
     earlier run got somewhere (under how the last run ended: failed and why, stopped, cut off, finished, in which
     stage), then a summary with Cancel and Start. A restore with more than one of the headset's backups asks which
     one; another than the way back is checked whole and made the way back (Use) before the restore starts. What is done is not done again unless its result is gone: each
     task's done check decides. -->
<script lang="ts">
  import Prepare from "../components/Prepare.svelte";
  import ProgressDialog from "../components/ProgressDialog.svelte";
  import { app, type Ready } from "../lib/app.svelte";
  import type { JobState } from "../lib/job";
  import type { Answers, Backup, KeptBackup } from "../lib/protocol";
  import type { RunState } from "../lib/run";
  import { duration, overall, runLeft, stageStatus, when } from "../lib/run";

  let { ready }: { ready: Ready } = $props();

  /** The workflow that writes the way back: its backup can be chosen. */
  const RESTORE = "restore";
  /** The headset's own backups, for a restore. */
  let backups = $state<KeptBackup[]>([]);
  /** The chosen backup's check (Use), under way before the restore starts. */
  let useJob = $state<JobState | null>(null);
  /** What starts once that check has passed. */
  let after: (() => Promise<void>) | null = null;

  $effect(() => {
    if (ready.workflow !== RESTORE || !app.codename) return;
    void app.engine
      .request<Backup>("backup", { codename: app.codename })
      .then((found) => (backups = found.backups.filter((b) => b.ours)))
      .catch(() => (backups = []));
  });

  // The check passed: the restore starts with what the owner chose. A failed one stays in its dialog.
  $effect(() => {
    if (useJob?.code !== 0 || !after) return;
    const go = after;
    after = null;
    useJob = null;
    void go();
  });

  const workflow = $derived(app.headset?.workflows.find((w) => w.key === ready.workflow));
  const shown = $derived<RunState>({
    run: "",
    workflow: ready.workflow,
    headset: app.headset?.name ?? "",
    stages: ready.stages.map((s) => ({
      ...s,
      tasks: s.tasks.map((t) => ({ ...t, fraction: null, progress: "", part: 0, partFraction: null })),
    })),
    notes: [],
    ask: null,
    instruct: null,
    log: [],
    started: null,
    finished: null,
    exited: false,
  });
  const tasks = $derived(shown.stages.flatMap((s) => s.tasks));
  const statuses = $derived(shown.stages.map((s) => stageStatus(s)));
  const complete = $derived(statuses.length > 0 && statuses.every((s) => s === "done"));
  const begun = $derived(tasks.some((t) => t.status !== "pending"));
  const next = $derived(shown.stages[overall(shown).stage]);
  const earlier = $derived(ready.earlier);
  const at = $derived(earlier ? when(earlier.at) : "");
  const cut = $derived(tasks.find((t) => t.status === "running"));
  /** The stage the last run ended in: its task's (a task's own title means little next to the questions). */
  const where = $derived(
    shown.stages.find((s) => s.tasks.some((t) => t.id === (earlier?.task || cut?.id)))?.title ?? "",
  );

  /** How the last run ended, over where the next one starts; "" before any run. */
  const context = $derived.by((): string => {
    const during = where ? ` during “${where}”` : "";
    if (complete) return `Every stage is done${earlier?.status === "done" && at ? `: it finished ${at}` : ""}.`;
    if (earlier?.status === "failed")
      return `The last run failed ${at}${during}${earlier.error ? `: ${earlier.error}` : ""}.`;
    if (earlier?.status === "stopped") return `The last run stopped ${at}${during}.`;
    if (earlier?.status === "running" || (begun && !earlier)) return `The last run did not finish${during}.`;
    return "";
  });

  // After a failure the engine's words say "Press Retry": the button says so too.
  const primary = $derived(
    complete ? `${ready.title} again` : earlier?.status === "failed" ? "Retry" : begun ? "Continue" : "Start",
  );
  const busy = $derived(app.running || app.jobRunning);
  /** How long it takes from RESTART: what is left when it goes on, else that stage and every one after it. */
  function takes(restart: string): string {
    if (!restart) return duration(runLeft(shown));
    const first = Math.max(0, shown.stages.findIndex((s) => s.id === restart));
    const again = shown.stages
      .slice(first)
      .map((s) => ({ ...s, tasks: s.tasks.map((t) => ({ ...t, status: "pending" as const })) }));
    return duration(runLeft({ ...shown, stages: again }));
  }

  /** The Wi-Fi in ANSWERS: its network's name, and a password typed here (null: the kept one, or none). */
  function answeredWifi(answers: Answers): { ssid: string; password: string | null } {
    for (const q of ready.questions) {
      const name = q.fields.find((f) => f.setting === "wifi_ssid")?.name;
      const secret = q.fields.find((f) => f.setting === "wifi_password")?.name;
      const values = answers[q.id]?.values ?? {};
      if (name) return { ssid: (values[name] ?? "").trim(), password: secret ? (values[secret] ?? null) : null };
    }
    return { ssid: "", password: null };
  }

  /** Start from RESTART with ANSWERS; the Wi-Fi typed there kept first when the owner asked (REMEMBER); BACKUP,
   *  another than the way back, checked whole and made the way back first. */
  async function begin(answers: Answers, restart: string, remember: boolean, backup: string): Promise<void> {
    if (backup) {
      after = () => begin(answers, restart, remember, "");
      try {
        useJob = await app.startJob("use", "backup_use", { codename: app.codename, name: backup });
      } catch (error) {
        after = null;
        app.fail(error, "The backup was not checked");
      }
      return;
    }
    const wifi = answeredWifi(answers);
    if (remember && wifi.ssid) {
      try {
        await app.setSettings({ wifi_ssid: wifi.ssid, ...(wifi.password ? { wifi_password: wifi.password } : {}) });
      } catch (error) {
        app.fail(error, "The Wi-Fi was not kept");
        return;
      }
    }
    await app.begin(ready.workflow, restart, ready.questions.length ? answers : undefined);
  }
</script>

<div class="ready">
  <Prepare
    questions={ready.questions}
    eyebrow="{app.headset?.name ?? 'Headset'} · {ready.title}"
    {context}
    bad={earlier?.status === "failed" && !complete}
    progress={{
      begun,
      complete,
      next: next?.title ?? "",
      stages: ready.stages.map((s) => ({ id: s.id, title: s.title })),
    }}
    {backups}
    {takes}
    erases={workflow?.erases ?? false}
    start={primary}
    {busy}
    onstart={(answers, restart, remember, backup) => void begin(answers, restart, remember, backup)}
    oncancel={() => app.leaveRun()}
  />
  {#if useJob}
    <ProgressDialog
      job={useJob}
      title="Checking the backup"
      text="Every file of the chosen backup is checked; then it is your way back and the restore starts."
      done="The backup is your way back now."
      onclose={() => {
        useJob = null;
        after = null;
      }}
    />
  {/if}
</div>

<style>
  .ready {
    max-width: 640px;
    margin: 0 auto;
    display: grid;
    gap: 16px;
  }
</style>
