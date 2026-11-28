<!-- SPDX-License-Identifier: Unlicense -->
<!-- An error or a warning the owner has to see, in a dialog closed with OK: what did not work, in the engine's own
     words. One at a time (app.alert); it sits over any other dialog. -->
<script lang="ts">
  import { app } from "../lib/app.svelte";
  import Icon from "./Icon.svelte";

  let { title, text }: { title: string; text: string } = $props();

  let dialog = $state<HTMLDialogElement>();
  let ok = $state<HTMLButtonElement>();

  $effect(() => {
    dialog?.showModal();
    ok?.focus();
  });

  function close(): void {
    dialog?.close();
    app.alert = null;
  }
</script>

<dialog bind:this={dialog} role="alertdialog" aria-labelledby="alert-title" aria-describedby="alert-text" onclose={close}>
  <div class="head">
    <span class="sign"><Icon name="alert" /></span>
    <h2 id="alert-title">{title}</h2>
  </div>
  <p id="alert-text" class="text">{text}</p>
  <div class="foot">
    <button class="btn primary" bind:this={ok} onclick={close}>OK</button>
  </div>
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
    width: 32px;
    height: 32px;
    border-radius: 50%;
    color: var(--red);
    background: color-mix(in srgb, var(--red) 14%, transparent);
    flex-shrink: 0;
  }

  .text {
    padding: 0 20px 16px 62px;
    line-height: 1.5;
    white-space: pre-line;
    overflow-wrap: anywhere;
  }

  .foot {
    display: flex;
    justify-content: flex-end;
    padding: 12px 20px;
    border-top: 1px solid var(--line);
  }
</style>
