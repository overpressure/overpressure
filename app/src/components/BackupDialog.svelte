<!-- SPDX-License-Identifier: Unlicense -->
<!-- The headset's backups on this computer: each with when it was made and its size, the way back (the one a
     restore writes) marked. Another of the headset's backups is checked whole before it becomes the way back;
     each can be exported into one file to keep somewhere else, and one that is neither the way back nor the
     headset's only backup deleted, after a confirmation. An exported backup comes back with Import. -->
<script lang="ts">
  import { app } from "../lib/app.svelte";
  import { pickPath } from "../lib/bridge";
  import type { JobState } from "../lib/job";
  import type { Backup, HeadsetEntry, JobKind, KeptBackup } from "../lib/protocol";
  import Icon from "./Icon.svelte";
  import Spinner from "./Spinner.svelte";
  import JobStatus from "./JobStatus.svelte";

  let { headset, onclose }: { headset: HeadsetEntry; onclose: () => void } = $props();

  const SUFFIX = ".overpressure-backup.tar";
  const FILTERS = [{ name: "overpressure backup", extensions: ["tar"] }];

  let dialog = $state<HTMLDialogElement>();
  let confirm = $state<HTMLDialogElement>();
  let backup = $state<Backup | null>(null);
  let job = $state<JobState | null>(null);
  let doomed = $state<KeptBackup | null>(null);
  let problem = $state("");

  const busy = $derived(app.running || app.jobRunning);
  const kept = $derived(backup?.backups ?? []);
  const ours = $derived(kept.filter((k) => k.ours).length);

  async function read(): Promise<void> {
    backup = await app.engine.request<Backup>("backup", { codename: headset.codename });
  }

  $effect(() => {
    dialog?.showModal();
    void read();
  });

  $effect(() => {
    if (job?.code === 0) void read();
  });

  function made(k: KeptBackup): string {
    return new Date(k.made * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  }

  function size(k: KeptBackup): string {
    return `${(k.size / 2 ** 30).toFixed(1)} GiB`;
  }

  /** Why K cannot be deleted, or "" when it can. */
  function keeps(k: KeptBackup): string {
    if (k.active) return "Your way back stays: choose another backup for it first";
    if (k.ours && ours <= 1) return "Your headset's only backup stays";
    return "";
  }

  async function exportBackup(k: KeptBackup): Promise<void> {
    const path = await pickPath({
      save: true,
      title: "Export the backup",
      suggested: `${headset.codename}-${k.name}${SUFFIX}`,
      filters: FILTERS,
    });
    if (path) await start("export", "backup_export", { path, name: k.active ? "" : k.name });
  }

  async function importBackup(): Promise<void> {
    const path = await pickPath({ title: "Import a backup", filters: FILTERS });
    if (path) await start("import", "backup_import", { path });
  }

  async function useBackup(k: KeptBackup): Promise<void> {
    await start("use", "backup_use", { name: k.name });
  }

  async function start(kind: JobKind, request: string, fields: Record<string, string>): Promise<void> {
    problem = "";
    try {
      job = await app.startJob(kind, request, { codename: headset.codename, ...fields });
    } catch (error) {
      app.say(error instanceof Error ? error.message : String(error));
    }
  }

  function askDelete(k: KeptBackup): void {
    doomed = k;
    confirm?.showModal();
  }

  async function deleteBackup(): Promise<void> {
    const k = doomed;
    confirm?.close();
    if (!k) return;
    problem = "";
    try {
      await app.engine.request("backup_delete", { codename: headset.codename, name: k.name });
    } catch (error) {
      problem = error instanceof Error ? error.message : String(error);
    }
    await read();
  }

  function close(): void {
    dialog?.close();
    onclose();
  }
</script>

<dialog bind:this={dialog} aria-labelledby="backup-title" {onclose}>
  <div class="title">
    <h2 id="backup-title">Backups</h2>
    <button class="iconbtn" aria-label="Close" onclick={close}><Icon name="close" /></button>
  </div>
  <div class="body">
    {#if backup === null}
      <p class="muted wait" role="status"><Spinner />Looking for them…</p>
    {:else if !kept.length}
      <div class="state warn">
        <Icon name="alert" />
        <div><b>None on this computer yet</b><small>The install makes one before it changes anything.</small></div>
      </div>
    {:else}
      {#if !backup.present}
        <div class="state warn">
          <Icon name="alert" />
          <div><b>No way back chosen</b><small>Choose one of your backups with Use.</small></div>
        </div>
      {/if}
      <ul class="list">
        {#each kept as k (k.name)}
          <li class:active={k.active}>
            <Icon name={k.active ? "shield" : "archive"} />
            <div class="what">
              <b data-tip={k.name} tabindex="-1">{k.name}</b>
              <small>
                {made(k)} · {size(k)}
                {#if k.active}· <span class="good">your way back</span>{:else if !k.ours}· <span class="warn"
                    >another headset's</span
                  >{/if}
              </small>
            </div>
            <div class="buttons">
              {#if !k.active && k.ours}
                <button
                  class="btn secondary small"
                  data-tip="Check it whole, then make it the backup a restore writes"
                  disabled={busy}
                  onclick={() => useBackup(k)}>Use</button
                >
              {/if}
              <button
                class="iconbtn"
                aria-label="Export {k.name}"
                data-tip="Copy it into one file, to keep it somewhere else"
                disabled={busy}
                onclick={() => exportBackup(k)}><Icon name="upload" /></button
              >
              <button
                class="iconbtn"
                aria-label="Delete {k.name}"
                data-tip={keeps(k) || "Delete it from this computer"}
                disabled={busy || Boolean(keeps(k))}
                onclick={() => askDelete(k)}><Icon name="trash" /></button
              >
            </div>
          </li>
        {/each}
      </ul>
      <p class="help">The way back is the backup a restore writes onto your headset.</p>
    {/if}
    {#if problem}<p class="problem" role="alert"><Icon name="alert" size={14} /> {problem}</p>{/if}
    {#if job}<JobStatus {job} />{/if}
  </div>
  <div class="foot">
    <button
      class="btn secondary"
      data-tip="Bring an exported backup onto this computer"
      disabled={busy}
      onclick={importBackup}><Icon name="download" /> Import…</button
    >
  </div>

  <dialog bind:this={confirm} aria-labelledby="delete-title" onclose={() => (doomed = null)}>
    <div class="title"><h2 id="delete-title">Delete this backup?</h2></div>
    <p class="dbody">
      {doomed?.name} ({doomed ? size(doomed) : ""}) is deleted from this computer for good: it cannot be undone. A copy
      you exported stays where you put it.
    </p>
    <div class="foot">
      <button class="btn secondary" onclick={() => confirm?.close()}>Cancel</button>
      <button class="btn danger" onclick={deleteBackup}><Icon name="trash" /> Delete</button>
    </div>
  </dialog>
</dialog>

<style>
  dialog {
    width: min(540px, calc(100vw - 32px));
  }

  .title {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 16px 20px 8px;
  }

  .body {
    padding: 0 20px 16px;
    display: grid;
    gap: 12px;
  }

  .state {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    padding: 12px;
    border-radius: 10px;
    border: 1px solid var(--line);
  }

  .state.warn {
    color: var(--warn-text);
    background: var(--warn-bg);
    border-color: var(--warn-line);
  }

  .state div,
  .what {
    display: grid;
    min-width: 0;
  }

  .state b,
  .what b {
    color: var(--text);
  }

  .list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    border: 1px solid var(--line);
    border-radius: 10px;
    overflow: hidden;
  }

  li {
    display: flex;
    gap: 10px;
    align-items: center;
    padding: 10px 12px;
    color: var(--muted);
  }

  li + li {
    border-top: 1px solid var(--line);
  }

  li.active {
    color: var(--good-text);
    background: var(--good-bg);
  }

  .what {
    flex: 1;
  }

  .what b {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .buttons {
    display: flex;
    align-items: center;
    gap: 4px;
    flex-shrink: 0;
  }

  .btn.small {
    padding: 4px 10px;
    font-size: 12px;
  }

  .btn.danger {
    background: var(--red);
    color: #fff;
  }

  small {
    font-size: 12px;
    color: var(--muted);
  }

  .good {
    color: var(--good-text);
    font-weight: 600;
  }

  .warn {
    color: var(--warn-text);
    font-weight: 600;
  }

  .help {
    color: var(--muted);
    font-size: 12px;
  }

  .problem {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--red);
    font-size: 12px;
  }

  .dbody {
    padding: 0 20px 16px;
    line-height: 1.5;
  }

  .foot {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    padding: 12px 20px;
    border-top: 1px solid var(--line);
  }

  .wait {
    display: flex;
    align-items: center;
    gap: 8px;
  }
</style>
