<!-- SPDX-License-Identifier: Unlicense -->
<!-- Something that runs for a while and must not be left half-way (a headset's update, the logs, an import): a dialog
     that cannot be closed while it runs (no close button, Escape does nothing), with its bar, what it does now and,
     at the end, how it ended and Close. -->
<script lang="ts">
  import { jobLine, type JobState } from "../lib/job";
  import Icon from "./Icon.svelte";
  import JobStatus from "./JobStatus.svelte";

  interface Props {
    job: JobState;
    title: string;
    /** What it does, in a sentence, while it runs. */
    text?: string;
    /** What the end says when it worked; "" shows its last line. */
    done?: string;
    onclose: () => void;
  }

  let { job, title, text = "", done = "", onclose }: Props = $props();

  let dialog = $state<HTMLDialogElement>();
  let close = $state<HTMLButtonElement>();
  const ended = $derived(job.code !== null);
  const failed = $derived(ended && job.code !== 0);

  $effect(() => {
    dialog?.showModal();
  });

  $effect(() => {
    if (ended) close?.focus();
  });

  /** Escape closes nothing while it runs, and only through Close afterwards. */
  function cancel(event: Event): void {
    event.preventDefault();
  }

  function finish(): void {
    dialog?.close();
    onclose();
  }
</script>

<dialog bind:this={dialog} aria-labelledby="progress-title" aria-busy={!ended} oncancel={cancel}>
  <div class="head">
    {#if ended}
      <span class="sign" class:bad={failed}><Icon name={failed ? "alert" : "check"} /></span>
    {/if}
    <h2 id="progress-title">{title}</h2>
  </div>
  <div class="body">
    {#if !ended}
      {#if text}<p class="text">{text}</p>{/if}
      <JobStatus {job} />
      <p class="hold muted">Keep overpressure open until this is done.</p>
    {:else if failed}
      <p class="text error">{job.error || jobLine(job)}</p>
    {:else}
      <p class="text">{done || jobLine(job)}</p>
    {/if}
  </div>
  {#if ended}
    <div class="foot">
      <button class="btn primary" bind:this={close} onclick={finish}>Close</button>
    </div>
  {/if}
</dialog>

<style>
  dialog {
    width: min(480px, calc(100vw - 32px));
  }

  .head {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 18px 20px 8px;
  }

  .sign {
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    border-radius: 50%;
    color: var(--good-text);
    background: var(--good-bg);
    flex-shrink: 0;
  }

  .sign.bad {
    color: var(--red);
    background: color-mix(in srgb, var(--red) 14%, transparent);
  }

  .body {
    display: grid;
    gap: 12px;
    padding: 4px 20px 18px;
  }

  .text {
    line-height: 1.5;
    overflow-wrap: anywhere;
  }

  .error {
    color: var(--red);
  }

  .hold {
    font-size: 12px;
  }

  .foot {
    display: flex;
    justify-content: flex-end;
    padding: 12px 20px;
    border-top: 1px solid var(--line);
  }
</style>
