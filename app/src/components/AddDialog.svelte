<!-- SPDX-License-Identifier: Unlicense -->
<!-- Add a headset: the catalogue, then its plugin's version: the newest stable, the newest beta or one release; under
     Developer options (folded away) a branch's newest commit, main first: a preview, untested. Then the download. A
     headset in development has only branches, with a warning. With CODENAME it opens at that headset's version
     (Change plugin version). -->
<script lang="ts">
  import { app } from "../lib/app.svelte";
  import type { JobState } from "../lib/job";
  import type { HeadsetEntry, Releases } from "../lib/protocol";
  import { shortSoc } from "../lib/words";
  import HeadsetArt from "./HeadsetArt.svelte";
  import Icon from "./Icon.svelte";
  import JobStatus from "./JobStatus.svelte";
  import Spinner from "./Spinner.svelte";

  let { codename = "", onclose }: { codename?: string; onclose: () => void } = $props();

  type Channel = "stable" | "beta" | "version" | "branch";

  let dialog = $state<HTMLDialogElement>();
  let search = $state("");
  let chosen = $state<HeadsetEntry | undefined>();
  let found = $state<Releases | null>(null);
  let failure = $state("");
  let channel = $state<Channel>("stable");
  let version = $state("");
  let branch = $state("main");
  /** Developer options unfolded: a branch to download. */
  let developer = $state(false);
  let job = $state<JobState | null>(null);
  let understood = $state(false);

  const matches = $derived(
    app.headsets.filter((h) =>
      `${h.name} ${h.codename} ${h.soc}`.toLowerCase().includes(search.trim().toLowerCase()),
    ),
  );
  const runs = $derived((found?.releases ?? []).filter((r) => !r.problem));
  const newestStable = $derived(runs.find((r) => !r.prerelease));
  const newest = $derived(runs[0]);

  $effect(() => {
    dialog?.showModal();
    const first = codename ? app.headsets.find((h) => h.codename === codename) : undefined;
    if (first) void choose(first);
  });

  async function choose(headset: HeadsetEntry): Promise<void> {
    chosen = headset;
    found = null;
    failure = "";
    understood = false;
    try {
      found = await app.engine.request<Releases>("releases", { codename: headset.codename });
      const record = found.record;
      branch = record.branch || found.branches?.[0] || "main";
      if (found.development || record.channel === "preview") channel = "branch";
      else if (record.pinned && record.tag) {
        channel = "version";
        version = record.tag.replace(/^v/, "");
      } else if (record.channel === "beta") channel = "beta";
      else channel = "stable";
      if (channel === "stable" && !newestStable) channel = "beta"; // stable is never a beta: nothing to take yet
      developer = channel === "branch";
      version ||= runs[0]?.version ?? "";
    } catch (error) {
      failure = error instanceof Error ? error.message : String(error);
    }
  }

  async function download(): Promise<void> {
    if (!chosen) return;
    failure = "";
    try {
      job = await app.startJob("download", "download", {
        codename: chosen.codename,
        channel: channel === "branch" ? "preview" : channel === "version" ? "stable" : channel,
        version: channel === "version" ? version : "",
        branch: channel === "branch" ? branch : "",
      });
    } catch (error) {
      app.fail(error, "The download did not start");
    }
  }

  /** A download under way keeps the dialog: no close, Escape does nothing, Back waits. */
  const downloading = $derived(job !== null && job.code === null);

  function close(): void {
    if (downloading) return;
    dialog?.close();
    onclose();
  }

  $effect(() => {
    if (job?.code === 0 && chosen) {
      const done = chosen.codename;
      setTimeout(() => {
        close();
        app.open(done);
        app.say(`Downloaded the ${chosen?.name ?? done} plugin.`);
      }, 600);
    }
  });
</script>

{#snippet branches()}
  <label class="channel">
    <input type="radio" bind:group={channel} value="branch" />
    <span
      ><b>A branch</b><small>Its newest commit: development state, untested on the headset. main is the preview.</small>
      <select
        bind:value={branch}
        disabled={channel !== "branch" || (job !== null && job.code === null)}
        aria-label="Branch"
      >
        {#each found?.branches ?? ["main"] as b (b)}<option value={b}>{b}</option>{/each}
      </select></span
    >
  </label>
{/snippet}

<dialog
  bind:this={dialog}
  aria-labelledby="add-title"
  aria-busy={downloading}
  oncancel={(e) => downloading && e.preventDefault()}
  onclose={onclose}
>
  <div class="title">
    <h2 id="add-title">{downloading ? "Downloading…" : chosen ? "Choose a plugin version" : "Add a headset"}</h2>
    {#if !downloading}<button class="iconbtn" aria-label="Close" onclick={close}><Icon name="close" /></button>{/if}
  </div>

  {#if !chosen}
    <label class="search">
      <Icon name="search" />
      <!-- svelte-ignore a11y_autofocus -->
      <input bind:value={search} placeholder="Search headsets…" aria-label="Search headsets" autofocus />
    </label>
    <div class="list">
      {#each matches as h (h.codename)}
        <button class="option" onclick={() => choose(h)}>
          <HeadsetArt codename={h.codename} name={h.name} size={52} />
          <span class="text">
            <b>{h.name}</b>
            <span class="muted" data-tip={h.soc || undefined}>{[shortSoc(h.soc), h.year || ""].filter(Boolean).join(" · ")}</span>
          </span>
          {#if h.downloaded}<span class="pill good">Added</span>
          {:else if h.development}<span class="pill warn">In development</span>{/if}
          <Icon name="right" />
        </button>
      {:else}
        <p class="muted empty">No headset matches.</p>
      {/each}
    </div>
  {:else}
    <div class="body">
      <div class="selected">
        <HeadsetArt codename={chosen.codename} name={chosen.name} size={52} />
        <div>
          <b>{chosen.name}</b>
          <p class="muted">{chosen.downloaded || "Not on this computer yet"}</p>
        </div>
      </div>
      {#if chosen.checkout}
        <p class="callout info">This is a development checkout: update it with git. Downloads never replace it.</p>
      {:else if failure}
        <p class="callout bad">{failure}</p>
      {:else if !found}
        <p class="muted wait" role="status"><Spinner />Looking for its plugin's releases…</p>
      {:else if found.development}
        <div class="callout">
          <Icon name="alert" size={20} />
          <div>
            <h3>In development</h3>
            <p>
              Not one release yet: only the newest development state, untested. It may not run at all, and a run
              may leave the headset needing its restore. For testing and development only.
            </p>
          </div>
        </div>
        {@render branches()}
        <label class="channel ack">
          <input type="checkbox" bind:checked={understood} />
          <span><b>I understand</b><small>Download it anyway.</small></span>
        </label>
        {#if job}<JobStatus {job} />{/if}
      {:else}
        <fieldset class="channels" disabled={job !== null && job.code === null}>
          <legend class="sr-only">Plugin version</legend>
          <label class="channel" class:none={!newestStable}>
            <input type="radio" bind:group={channel} value="stable" disabled={!newestStable} />
            <span
              ><b>Newest stable</b><small
                >{#if newestStable}Recommended.{:else}<Icon name="info" size={13} /> No stable release is out yet.{/if}</small
              ></span
            >
            <span class="version">{newestStable?.version ?? ""}</span>
          </label>
          <label class="channel">
            <input type="radio" bind:group={channel} value="beta" />
            <span><b>Newest beta</b><small>Betas too: for testing, and they can break things.</small></span>
            <span class="version">{newest?.version ?? ""}</span>
          </label>
          <label class="channel">
            <input type="radio" bind:group={channel} value="version" />
            <span
              ><b>One release</b><small>Kept as it is: updates leave it.</small>
              <select bind:value={version} disabled={channel !== "version"} aria-label="Release">
                {#each runs as r (r.version)}<option value={r.version}>{r.version}{r.prerelease ? " (beta)" : ""}</option>{/each}
              </select></span
            >
          </label>
          <details
            class="developer"
            bind:open={developer}
            ontoggle={() => !developer && channel === "branch" && (channel = newestStable ? "stable" : "beta")}
          >
            <summary>Developer options</summary>
            {@render branches()}
          </details>
        </fieldset>
        {#if job}<JobStatus {job} />{/if}
      {/if}
    </div>
    <div class="foot">
      {#if !codename}
        <button class="btn ghost" disabled={downloading} onclick={() => (chosen = undefined)}
          ><Icon name="left" /> Back</button
        >
      {:else}<span></span>{/if}
      <button
        class="btn primary"
        disabled={!found ||
          chosen.checkout ||
          (found.development && !understood) ||
          (job !== null && job.code === null) ||
          app.running ||
          app.jobRunning}
        onclick={download}><Icon name="download" /> Download</button
      >
    </div>
  {/if}
</dialog>

<style>
  .title {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 16px 20px 12px;
  }

  .search {
    display: flex;
    align-items: center;
    gap: 9px;
    margin: 0 20px 8px;
    padding: 0 12px;
    height: 38px;
    border-radius: 8px;
    border: 1px solid var(--line);
    background: var(--inset);
    color: var(--muted);
  }

  .search:focus-within {
    border-color: var(--blue);
  }

  .search input {
    flex: 1;
    border: 0;
    outline: none;
    background: transparent;
    color: var(--text);
  }

  .list {
    padding: 0 12px 12px;
  }

  .option {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 10px 8px;
    border-radius: 8px;
    border: 1px solid transparent;
    text-align: left;
    color: var(--muted);
  }

  .option:hover:not(:disabled) {
    background: var(--selected);
    border-color: var(--blue);
  }

  .option:disabled {
    opacity: 0.6;
  }

  .text {
    flex: 1;
    display: grid;
    color: var(--text);
  }

  .text .muted {
    font-size: 12px;
  }

  .empty {
    padding: 16px 8px;
  }

  .body {
    padding: 0 20px 16px;
    display: grid;
    gap: 12px;
  }

  .selected {
    display: flex;
    align-items: center;
    gap: 12px;
    padding-bottom: 12px;
    border-bottom: 1px solid var(--line);
  }

  .selected p {
    font-size: 12px;
  }

  .channels {
    border: 0;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 6px;
  }

  .channel {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid var(--line);
    cursor: pointer;
  }

  .channel.none {
    opacity: 0.55;
    cursor: not-allowed;
  }

  .channel.none small {
    display: flex;
    align-items: center;
    gap: 4px;
  }

  .channel:has(input:checked) {
    border-color: var(--blue);
    background: var(--selected);
  }

  .channel input {
    margin-top: 3px;
    accent-color: var(--blue);
  }

  .channel > span:not(.version) {
    flex: 1;
    display: grid;
    gap: 2px;
  }

  small {
    font-size: 12px;
    color: var(--muted);
  }

  .version {
    font-size: 11px;
    color: var(--muted);
    white-space: nowrap;
  }

  .developer {
    display: grid;
    gap: 6px;
  }

  .developer summary {
    width: fit-content;
    padding: 6px 2px;
    color: var(--muted);
    font-size: 12px;
    cursor: pointer;
  }

  .developer summary:hover {
    color: var(--blue);
  }

  .developer[open] summary {
    margin-bottom: 6px;
  }

  select {
    margin-top: 6px;
    padding: 5px 8px;
    border-radius: 6px;
    border: 1px solid var(--line);
    background: var(--inset);
  }

  .foot {
    display: flex;
    justify-content: space-between;
    padding: 12px 20px;
    border-top: 1px solid var(--line);
  }

  .callout {
    font-size: 12px;
  }

  .callout p {
    margin-top: 2px;
    line-height: 1.5;
  }

  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .wait {
    display: flex;
    align-items: center;
    gap: 8px;
  }
</style>
