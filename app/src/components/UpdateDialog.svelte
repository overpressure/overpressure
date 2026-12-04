<!-- SPDX-License-Identifier: Unlicense -->
<!-- A newer overpressure: its notes, and Update and restart (the installed app replaces itself: the download is
     checked against the key it was built with, the engine ends, the app restarts) or, for overpressure from a
     folder, its release's page. Not while a run or a job is under way. Skip this version keeps it from opening by
     itself and from the header's badge; Settings' About still offers it. -->
<script lang="ts">
  import { app } from "../lib/app.svelte";
  import { installUpdate, restartApp } from "../lib/bridge";
  import { blocks } from "../lib/notes";
  import type { Span } from "../lib/notes";
  import type { AppUpdate } from "../lib/protocol";
  import Icon from "./Icon.svelte";
  import Spinner from "./Spinner.svelte";

  let { update, installs }: { update: AppUpdate; installs: boolean } = $props();

  let dialog = $state<HTMLDialogElement>();
  let primary = $state<HTMLElement>();
  let working = $state(false);
  let done = $state(0);
  let total = $state<number | null>(null);
  let failure = $state("");
  const busy = $derived(app.running || app.jobRunning);
  const mb = (bytes: number): string => (bytes / 1e6).toFixed(1);
  const line = $derived(
    total ? `Downloading… ${mb(done)} of ${mb(total)} MB` : done ? `Downloading… ${mb(done)} MB` : "Downloading…",
  );

  const notes = $derived(blocks(update.notes));
  /** The version that runs, short: "2026.12.0 beta 2" out of "overpressure 2026.12.0 beta 2 (2026.12.0b2, …)". */
  const current = $derived((app.hello?.version ?? "").replace(/^overpressure /, "").replace(/ \(.*$/, ""));

  $effect(() => {
    dialog?.showModal();
    primary?.focus(); // the step to take, rather than the close button's focus ring
  });

  async function install(): Promise<void> {
    working = true;
    failure = "";
    done = 0;
    total = null;
    try {
      if (!update.manifest) {
        // The demo: nothing downloads.
        for (total = 30e6; done < total; done += 6e6) await new Promise((r) => setTimeout(r, 250));
        app.say("Demo: nothing was installed.");
        close();
        return;
      }
      await installUpdate(update.manifest, update.semver, (d, t) => {
        done = d;
        total = t;
      });
    } catch (error) {
      failure = error instanceof Error ? error.message : String(error);
    } finally {
      working = false;
    }
  }

  function close(): void {
    dialog?.close();
  }
</script>

<dialog
  bind:this={dialog}
  class="update"
  aria-labelledby="update-title"
  oncancel={(e) => working && e.preventDefault()}
  onclose={() => (app.updateOpen = false)}
>
  <header class="head">
    <span class="mark" aria-hidden="true"><Icon name="up" size={18} /></span>
    <div class="heading">
      <h2 id="update-title">overpressure {update.words} is out</h2>
      {#if current}<p class="sub">You have {current}</p>{/if}
    </div>
    <button class="iconbtn" aria-label="Later" disabled={working} onclick={close}><Icon name="close" /></button>
  </header>

  <div class="body">
    {#if notes.length || update.page}
      <section class="notes" aria-labelledby="update-notes">
        <div class="notes-head">
          <h3 id="update-notes">What's new</h3>
          {#if update.page}<a href={update.page} target="_blank" rel="noreferrer">Full release notes</a>{/if}
        </div>
        {#if notes.length}
          <div class="notes-text">
            {#each notes as block, i (i)}
              {#if block.kind === "heading"}
                <h4>{@render inline(block.spans)}</h4>
              {:else if block.kind === "paragraph"}
                <p>{@render inline(block.spans)}</p>
              {:else}
                <ul>
                  {#each block.items as item, j (j)}<li>{@render inline(item)}</li>{/each}
                </ul>
              {/if}
            {/each}
          </div>
        {/if}
      </section>
    {/if}

    {#if working && total && done >= total}
      <p class="state wait" role="status"><Spinner />Installing… overpressure restarts when it is done.</p>
    {:else if working}
      <div class="progress" role="status">
        <div class="bar" class:unknown={!total}><span style:width="{total ? (done / total) * 100 : 30}%"></span></div>
        <p>{line}</p>
      </div>
    {:else if busy}
      <p class="callout"><Icon name="info" /> Let what runs finish first: the update restarts overpressure.</p>
    {:else if installs}
      <p class="state">overpressure restarts with the new version. Your data stays where it is.</p>
    {:else}
      <p class="state">This overpressure runs from its folder: download the new release from its page.</p>
    {/if}
    {#if failure}<p class="callout bad"><Icon name="alert" /> {failure}</p>{/if}
  </div>

  <footer class="foot">
    {#if !app.appUpdateSkipped}
      <button class="btn ghost" disabled={working} onclick={() => void app.skipAppUpdate()}>Skip this version</button>
    {/if}
    <span class="gap"></span>
    <button class="btn ghost" disabled={working} onclick={close}>Later</button>
    {#if installs && failure}
      <!-- Its install may have ended the engine: the version installed so far starts again with a new one. -->
      <button class="btn primary" bind:this={primary} onclick={() => void restartApp()}>Restart overpressure</button>
    {:else if installs}
      <button class="btn primary" bind:this={primary} disabled={working || busy} onclick={install}
        ><Icon name="download" size={15} /> {working ? "Updating…" : "Update and restart"}</button
      >
    {:else if update.page}
      <a class="btn primary" bind:this={primary} href={update.page} target="_blank" rel="noreferrer">Open its page</a>
    {/if}
  </footer>
</dialog>

{#snippet inline(parts: Span[])}
  {#each parts as part, k (k)}
    {#if part.code}<code>{part.text}</code>
    {:else if part.href}<a href={part.href} target="_blank" rel="noreferrer">{part.text}</a>
    {:else}{part.text}{/if}
  {/each}
{/snippet}

<style>
  dialog.update {
    width: min(540px, calc(100vw - 32px));
  }

  .head {
    display: flex;
    align-items: flex-start;
    gap: 12px;
    padding: 18px 16px 14px 20px;
  }

  .mark {
    flex-shrink: 0;
    width: 36px;
    height: 36px;
    border-radius: 10px;
    display: grid;
    place-items: center;
    background: var(--blue-bg);
    color: var(--blue-text);
  }

  .heading {
    flex: 1;
    min-width: 0;
    display: grid;
    gap: 2px;
    padding-top: 1px;
  }

  h2 {
    font-size: 15px;
    font-weight: 650;
    line-height: 1.35;
  }

  .sub {
    color: var(--muted);
    font-size: 12px;
  }

  .body {
    padding: 0 20px 18px;
    display: grid;
    gap: 14px;
    font-size: 13px;
  }

  .notes {
    border: 1px solid var(--line);
    border-radius: 10px;
    background: var(--inset);
    overflow: hidden;
  }

  .notes-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    padding: 9px 14px;
    border-bottom: 1px solid var(--line);
  }

  .notes-head h3 {
    color: var(--muted);
    font-size: 11px;
    font-weight: 650;
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }

  .notes-head a {
    font-size: 12px;
  }

  .notes-text {
    max-height: 260px;
    overflow: auto;
    padding: 10px 14px 12px;
    display: grid;
    gap: 8px;
    font-size: 12.5px;
    line-height: 1.5;
  }

  /* A long link or name wraps rather than widening the notes past their panel. */
  .notes-text > * {
    min-width: 0;
    overflow-wrap: anywhere;
  }

  .notes-text h4 {
    margin: 4px 0 0;
    font-size: 12.5px;
    font-weight: 650;
  }

  .notes-text h4:first-child {
    margin-top: 0;
  }

  .notes-text ul {
    margin: 0;
    padding-left: 18px;
    display: grid;
    gap: 4px;
  }

  .notes-text code {
    padding: 0 4px;
    border-radius: 4px;
    background: var(--pill-bg);
    font: 11.5px/1.5 ui-monospace, "Cascadia Mono", Menlo, monospace;
  }

  .state {
    color: var(--muted);
    font-size: 12.5px;
  }

  .progress {
    display: grid;
    gap: 6px;
  }

  .progress p {
    font-size: 12px;
    color: var(--muted);
  }

  .bar {
    height: 6px;
    border-radius: 3px;
    background: var(--track);
    overflow: hidden;
  }

  .bar span {
    display: block;
    height: 100%;
    border-radius: 3px;
    background: var(--blue);
    transition: width 0.3s ease;
  }

  .bar.unknown span {
    animation: fro 1.4s ease-in-out infinite alternate;
  }

  @keyframes fro {
    from {
      transform: translateX(0);
    }
    to {
      transform: translateX(233%);
    }
  }

  .foot {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    padding: 12px 20px;
    border-top: 1px solid var(--line);
  }

  .foot .btn {
    white-space: nowrap;
  }

  .gap {
    flex: 1;
  }

  /* A ghost button's label lines up with the notes' edge, not its invisible box. */
  .foot > .btn.ghost:first-child {
    margin-left: -14px;
  }

  .wait {
    display: flex;
    align-items: center;
    gap: 8px;
  }
</style>
