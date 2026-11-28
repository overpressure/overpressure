<!-- SPDX-License-Identifier: Unlicense -->
<!-- What a workflow asks, answered before it starts, so that the run itself goes on without the owner: something to
     do first (plug the headset in), a consent, a form (Wi-Fi, the SSH key). A field the owner keeps a value for in
     Settings starts filled in; a kept password or key is never shown or sent from here: the start fills it in. -->
<script lang="ts">
  import { untrack } from "svelte";
  import type { Answers, AskField, Question } from "../lib/protocol";
  import Icon from "./Icon.svelte";

  interface Props {
    questions: Question[];
    /** The answers as the engine takes them; complete says whether every required one is given. */
    answers?: Answers;
    complete?: boolean;
    /** Keep the Wi-Fi typed here in Settings, for later installs and other headsets. */
    rememberWifi?: boolean;
  }

  let {
    questions,
    answers = $bindable({}),
    complete = $bindable(false),
    rememberWifi = $bindable(false),
  }: Props = $props();

  const PSK = { least: 8, most: 63 };

  let checked = $state<Record<string, boolean>>({});
  // What the fields start with: what the owner keeps (the page is made anew for each workflow).
  let values = $state<Record<string, Record<string, string>>>(
    untrack(() =>
      Object.fromEntries(questions.map((q) => [q.id, Object.fromEntries(q.fields.map((f) => [f.name, f.value ?? ""]))])),
    ),
  );

  /** A field filled in from Settings and shown as such: the kept key. */
  const fromSettings = (f: AskField): boolean => f.setting === "ssh_public_key" && Boolean(f.value);
  const hasWifi = $derived(questions.some((q) => q.fields.some((f) => f.setting?.startsWith("wifi_"))));

  /** What is wrong with a form's answer, in words; "" when it can go. */
  function problem(q: Question): string {
    const own = values[q.id] ?? {};
    for (const f of q.fields) {
      const value = (own[f.name] ?? "").trim();
      if (!f.optional && !value && !fromSettings(f) && !f.saved) return `${f.label} is needed.`;
    }
    const ssidField = q.fields.find((f) => f.setting === "wifi_ssid");
    const passField = q.fields.find((f) => f.setting === "wifi_password");
    if (ssidField && passField) {
      const ssid = (own[ssidField.name] ?? "").trim();
      const password = own[passField.name] ?? "";
      if (password && !ssid) return "Enter the network's name too, or leave both empty to skip Wi-Fi.";
      const hex = password.length === 64 && /^[0-9a-f]+$/i.test(password);
      if (password && !hex && (password.length < PSK.least || password.length > PSK.most))
        return `A Wi-Fi password has ${PSK.least} to ${PSK.most} characters.`;
    }
    return "";
  }

  $effect(() => {
    const found: Answers = {};
    let ok = true;
    for (const q of questions) {
      const own = values[q.id] ?? {};
      if (q.kind === "form") {
        if (problem(q)) ok = false;
        const given: Record<string, string | null> = {};
        for (const f of q.fields) {
          const value = own[f.name] ?? "";
          // A kept key, or a kept password left empty: the start fills it in from Settings.
          given[f.name] = fromSettings(f) || (f.secret && f.saved && !value) ? null : value;
        }
        found[q.id] = { accepted: true, values: given };
      } else {
        if (!checked[q.id]) ok = false;
        found[q.id] = { accepted: Boolean(checked[q.id]), values: {} };
      }
    }
    answers = found;
    complete = ok;
  });
</script>

<section class="questions" aria-labelledby="before-title">
  <div class="intro">
    <h3 id="before-title">Before you start</h3>
    <p class="muted">
      Answer these now: the run then goes on without you. Where the headset needs you on the way (it has to be
      plugged in again, say), the run shows what to do and goes on by itself once it sees the headset.
    </p>
  </div>

  {#each questions as q (q.id)}
    {@const wrong = q.kind === "form" ? problem(q) : ""}
    <div class="question {q.kind}">
      <span class="mark"><Icon name={q.kind === "confirm" ? "alert" : q.kind === "action" ? "plug" : "settings"} /></span>
      <div class="body">
        <b>{q.title}</b>
        <p class="text">{q.text}</p>
        {#if q.kind === "form"}
          <div class="fields">
            {#each q.fields as f (f.name)}
              {#if fromSettings(f)}
                <div class="field">
                  <span>{f.label}</span>
                  <code title={f.value}>{f.value}</code>
                  <small class="muted">From Settings: change it there.</small>
                </div>
              {:else}
                <label class="field"
                  ><span>{f.label}{f.optional ? " (optional)" : ""}</span>
                  <input
                    type={f.secret ? "password" : "text"}
                    autocomplete={f.secret ? "new-password" : "off"}
                    placeholder={f.secret && f.saved ? "Kept in Settings: type to use another" : ""}
                    bind:value={values[q.id]![f.name]}
                  /></label
                >
              {/if}
            {/each}
          </div>
          {#if wrong}<p class="wrong"><Icon name="alert" size={13} /> {wrong}</p>{/if}
        {:else}
          <label class="check">
            <input type="checkbox" bind:checked={checked[q.id]} />
            <span>{q.kind === "confirm" ? `Yes: ${q.accept.toLowerCase()}` : "Done"}</span>
          </label>
        {/if}
      </div>
    </div>
  {/each}

  {#if hasWifi}
    <label class="check keep">
      <input type="checkbox" bind:checked={rememberWifi} />
      <span>Keep this Wi-Fi in Settings, for later installs and your other headsets (the password protected for your user)</span>
    </label>
  {/if}
</section>

<style>
  .questions {
    display: grid;
    gap: 10px;
    padding: 18px 20px;
    border: 1px solid var(--line);
    border-radius: 14px;
    background: var(--panel);
  }

  .intro {
    display: grid;
    gap: 4px;
  }

  h3 {
    font-size: 16px;
    font-weight: 650;
  }

  .muted {
    font-size: 12px;
    line-height: 1.5;
  }

  .question {
    display: flex;
    gap: 12px;
    padding: 12px;
    border-radius: 10px;
    border: 1px solid var(--line);
  }

  .question.confirm {
    border-color: var(--warn-line);
    background: var(--warn-bg);
  }

  .mark {
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    flex-shrink: 0;
    border-radius: 50%;
    background: var(--inset);
    color: var(--muted);
  }

  .confirm .mark {
    color: var(--warn-text);
  }

  .body {
    display: grid;
    gap: 6px;
    min-width: 0;
    flex: 1;
  }

  .text {
    font-size: 13px;
    line-height: 1.55;
    white-space: pre-line;
  }

  .fields {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 10px;
  }

  .field {
    display: grid;
    gap: 5px;
    font-size: 12px;
    color: var(--muted);
    min-width: 0;
  }

  .field input,
  .field code {
    padding: 7px 10px;
    border-radius: 6px;
    border: 1px solid var(--line);
    background: var(--inset);
    color: var(--text);
    font-size: 13px;
  }

  .field code {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font: 12px/1.4 ui-monospace, "Cascadia Mono", Menlo, monospace;
  }

  .check {
    display: inline-flex;
    align-items: flex-start;
    gap: 8px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
  }

  .check input {
    width: 16px;
    height: 16px;
    margin-top: 1px;
    accent-color: var(--blue);
    flex-shrink: 0;
  }

  .keep {
    font-weight: 400;
    color: var(--muted);
  }

  .wrong {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--warn-text);
    font-size: 12px;
  }
</style>
