<!-- SPDX-License-Identifier: Unlicense -->
<!-- What a workflow asks, answered before it starts so that the run goes on without the owner: one question at a time,
     its first sentence shown and the rest folded under More, and the button is the answer (It's done, the consent's
     own words, Next or Skip). The last one's button starts the run. A field the owner keeps a value for in Settings
     starts filled in; a kept password or key is never shown or sent from here: the start fills it in. -->
<script lang="ts">
  import { untrack } from "svelte";
  import type { Answers, AskField, Question } from "../lib/protocol";
  import Icon, { type IconName } from "./Icon.svelte";

  interface Props {
    questions: Question[];
    /** What the card is about: the headset and the workflow (PICO 4 · Install). */
    eyebrow: string;
    /** One sentence before the first question: how the last run ended, or what the workflow does. */
    context?: string;
    /** A context that says something failed. */
    bad?: boolean;
    /** What the last step's button says: Start, Continue, Retry, … */
    start: string;
    /** Start with these answers; the Wi-Fi typed here is kept first when rememberWifi. */
    onstart: (answers: Answers, rememberWifi: boolean) => void;
    busy?: boolean;
  }

  let { questions, eyebrow, context = "", bad = false, start, onstart, busy = false }: Props = $props();

  const PSK = { least: 8, most: 63 };
  const ICONS: Record<Question["kind"], IconName> = { action: "plug", confirm: "alert", form: "settings" };

  let step = $state(0);
  let more = $state(false);
  let rememberWifi = $state(false);
  // What the fields start with: what the owner keeps (the page is made anew for each workflow).
  let values = $state<Record<string, Record<string, string>>>(
    untrack(() =>
      Object.fromEntries(questions.map((q) => [q.id, Object.fromEntries(q.fields.map((f) => [f.name, f.value ?? ""]))])),
    ),
  );

  const q = $derived(questions[step]!);
  const last = $derived(step === questions.length - 1);
  const own = $derived(values[q.id] ?? {});
  /** The text's first sentence leads; the rest waits under More. */
  const lead = $derived(q.text.match(/^[\s\S]*?[.!?](?=\s|$)/)?.[0] ?? q.text);
  const rest = $derived(q.text.slice(lead.length).trim());

  /** A field filled in from Settings and shown as such: the kept key. */
  const fromSettings = (f: AskField): boolean => f.setting === "ssh_public_key" && Boolean(f.value);
  const isWifi = $derived(q.fields.some((f) => f.setting?.startsWith("wifi_")));
  const empty = $derived(q.fields.every((f) => !(own[f.name] ?? "").trim() && !fromSettings(f) && !f.saved));

  /** What is wrong with this form's answer, in words; "" when it can go. */
  const wrong = $derived.by((): string => {
    if (q.kind !== "form") return "";
    for (const f of q.fields) {
      if (!f.optional && !(own[f.name] ?? "").trim() && !fromSettings(f) && !f.saved) return `${f.label} is needed.`;
    }
    const ssid = q.fields.find((f) => f.setting === "wifi_ssid");
    const pass = q.fields.find((f) => f.setting === "wifi_password");
    if (ssid && pass) {
      const name = (own[ssid.name] ?? "").trim();
      const password = own[pass.name] ?? "";
      if (password && !name) return "Enter the network's name too, or leave both empty to skip Wi-Fi.";
      const hex = password.length === 64 && /^[0-9a-f]+$/i.test(password);
      if (password && !hex && (password.length < PSK.least || password.length > PSK.most))
        return `A Wi-Fi password has ${PSK.least} to ${PSK.most} characters.`;
    }
    return "";
  });

  /** The button's words: the answer it gives. */
  const answer = $derived(
    last ? start : q.kind === "action" ? "It's done" : q.kind === "confirm" ? q.accept : empty ? "Skip" : "Next",
  );

  function answers(): Answers {
    const found: Answers = {};
    for (const each of questions) {
      const given: Record<string, string | null> = {};
      for (const f of each.fields) {
        const value = values[each.id]?.[f.name] ?? "";
        // A kept key, or a kept password left empty: the start fills it in from Settings.
        given[f.name] = fromSettings(f) || (f.secret && f.saved && !value) ? null : value;
      }
      found[each.id] = { accepted: true, values: given };
    }
    return found;
  }

  function next(): void {
    if (wrong) return;
    more = false;
    if (last) onstart(answers(), rememberWifi);
    else step += 1;
  }

  function back(): void {
    more = false;
    step = Math.max(0, step - 1);
  }
</script>

<section class="questions" aria-label="{eyebrow}: before it starts">
  <div class="top">
    <p class="eyebrow">{eyebrow}</p>
    <span class="count">Question {step + 1} of {questions.length}</span>
  </div>
  {#if context && step === 0}<p class="context" class:bad>{context}</p>{/if}
  <div class="dots" aria-hidden="true">
    {#each questions as each, i (each.id)}<span class:done={i < step} class:now={i === step}></span>{/each}
  </div>

  <form
    class="question {q.kind}"
    onsubmit={(e) => {
      e.preventDefault();
      next();
    }}
  >
    <div class="head">
      <span class="mark"><Icon name={ICONS[q.kind]} /></span>
      <h4>{q.title}</h4>
    </div>
    <p class="lead">{lead}</p>
    {#if rest}
      {#if more}<p class="rest">{rest}</p>{/if}
      <button type="button" class="link" onclick={() => (more = !more)}>{more ? "Less" : "More"}</button>
    {/if}

    {#if q.kind === "form"}
      <div class="fields">
        {#each q.fields as f (f.name)}
          {#if fromSettings(f)}
            <div class="field">
              <span>{f.label}</span>
              <code title={f.value}>{f.value}</code>
              <small>From Settings: change it there.</small>
            </div>
          {:else}
            <label class="field"
              ><span>{f.label}{f.optional ? " (optional)" : ""}</span>
              <input
                type={f.secret ? "password" : "text"}
                autocomplete={f.secret ? "new-password" : "off"}
                placeholder={f.secret && f.saved ? "Kept in Settings" : ""}
                bind:value={values[q.id]![f.name]}
              /></label
            >
          {/if}
        {/each}
      </div>
      {#if isWifi && !empty}
        <label class="keep">
          <input type="checkbox" bind:checked={rememberWifi} />
          <span>Keep it in Settings for later installs</span>
        </label>
      {/if}
      {#if wrong}<p class="wrong"><Icon name="alert" size={13} /> {wrong}</p>{/if}
    {/if}

    <div class="actions">
      {#if step > 0}<button type="button" class="btn ghost" onclick={back}><Icon name="left" /> Back</button>{/if}
      <span class="grow"></span>
      <button
        type="submit"
        class="btn primary"
        class:danger={q.kind === "confirm" && !last}
        disabled={Boolean(wrong) || (last && busy)}>{answer}</button
      >
    </div>
  </form>
</section>

<style>
  .questions {
    display: grid;
    gap: 12px;
    padding: 20px 24px 18px;
    border: 1px solid var(--line);
    border-radius: 14px;
    background: var(--panel);
  }

  .top {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
  }

  .eyebrow {
    color: var(--muted);
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.02em;
  }

  .context {
    color: var(--muted);
    font-size: 13px;
    line-height: 1.5;
  }

  .context.bad {
    color: var(--bad-text);
  }

  .count {
    color: var(--muted);
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }

  .dots {
    display: flex;
    gap: 6px;
  }

  .dots span {
    flex: 1;
    height: 4px;
    border-radius: 2px;
    background: var(--line);
  }

  .dots span.done {
    background: var(--blue);
  }

  .dots span.now {
    background: color-mix(in srgb, var(--blue) 55%, var(--line));
  }

  .question {
    display: grid;
    gap: 10px;
    padding-top: 4px;
  }

  .head {
    display: flex;
    align-items: center;
    gap: 10px;
  }

  h4 {
    font-size: 17px;
    font-weight: 650;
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
    background: var(--warn-bg);
    color: var(--warn-text);
  }

  .lead {
    font-size: 14px;
    line-height: 1.55;
  }

  .rest {
    color: var(--muted);
    font-size: 13px;
    line-height: 1.55;
    white-space: pre-line;
  }

  .link {
    justify-self: start;
    color: var(--blue-text);
    font-size: 12px;
    font-weight: 600;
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
    padding: 8px 10px;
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

  .keep {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    color: var(--muted);
    font-size: 12px;
    cursor: pointer;
  }

  .keep input {
    width: 15px;
    height: 15px;
    accent-color: var(--blue);
  }

  .wrong {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--warn-text);
    font-size: 12px;
  }

  .actions {
    display: flex;
    align-items: center;
    gap: 8px;
    padding-top: 4px;
  }

  .grow {
    flex: 1;
  }
</style>
