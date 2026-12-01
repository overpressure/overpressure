<!-- SPDX-License-Identifier: Unlicense -->
<!-- A workflow's preparation, one step at a time in one card, so that the run then goes on without the owner:
     first what it asks (what to do first, Wi-Fi, the SSH key; its short text under the title, the button the
     answer), then which backup a restore writes when the headset has more than one (the way back first), then
     where it starts when an earlier run got somewhere (how it ended, then go on, start over, or a stage chosen in
     a list), last a summary with Change beside each answer, Cancel and Start. A consent is no
     step: it stands under the summary, "By clicking Start below, I agree …" and why, and Start gives it. Back
     sits beside the main button. A field the owner keeps a value for in Settings starts filled in; a kept password or key is never
     shown or sent from here: the start fills it in. -->
<script lang="ts" module>
  /** Where an earlier run left the workflow: what can go on, and from where. */
  export interface Progress {
    /** An earlier run got somewhere: the owner chooses where this one starts. */
    begun: boolean;
    /** Every stage is done: it can only run again, from the start or a stage. */
    complete: boolean;
    /** The stage a run that goes on starts with. */
    next: string;
    stages: { id: string; title: string }[];
  }
</script>

<script lang="ts">
  import { untrack } from "svelte";
  import type { Answers, AskField, KeptBackup, Question } from "../lib/protocol";
  import Icon, { type IconName } from "./Icon.svelte";
  import { pickPath } from "../lib/bridge";


  interface Props {
    questions: Question[];
    /** What the card is about: the headset and the workflow (PICO 4 · Install). */
    eyebrow: string;
    /** How the last run ended, one sentence at the top of Where should it start. */
    context?: string;
    /** The context says something failed. */
    bad?: boolean;
    progress: Progress;
    /** The headset's own backups a restore can write, the newest first: two or more ask which one. */
    backups?: KeptBackup[];
    /** How long it takes from RESTART ("" goes on where it stopped), in words; "" when unknown. */
    takes?: (restart: string) => string;
    erases?: boolean;
    /** The start button's words when it goes on where it stopped: Start, Continue, Retry, … */
    start: string;
    busy?: boolean;
    /** Start with the answers, from RESTART ("" goes on where it stopped); the typed Wi-Fi kept when REMEMBER;
     *  BACKUP is the backup chosen when it is not the way back ("" otherwise). */
    onstart: (answers: Answers, restart: string, remember: boolean, backup: string) => void;
    oncancel: () => void;
  }

  let {
    questions,
    eyebrow,
    context = "",
    bad = false,
    progress,
    backups = [],
    takes = () => "",
    erases = false,
    start,
    busy = false,
    onstart,
    oncancel,
  }: Props = $props();

  const PSK = { least: 8, most: 63 };
  const ICONS: Record<Question["kind"], IconName> = { action: "plug", confirm: "alert", form: "settings" };

  type Step = { kind: "question"; q: Question } | { kind: "backup" } | { kind: "start" } | { kind: "ready" };
  const choosing = $derived(backups.length > 1);
  /** The consents: agreed to by Start, under the summary. */
  const consents = $derived(questions.filter((q) => q.kind === "confirm"));
  const asked = $derived(questions.filter((q) => q.kind !== "confirm"));
  const steps = $derived<Step[]>([
    ...asked.map((q): Step => ({ kind: "question", q })),
    ...(choosing ? [{ kind: "backup" } as Step] : []),
    ...(progress.begun ? [{ kind: "start" } as Step] : []),
    { kind: "ready" },
  ]);

  let index = $state(0);
  let rememberWifi = $state(false);
  /** Where it starts: on (where it stopped), over (every stage), or a stage. */
  let from = $state<"on" | "over" | "stage">(untrack(() => (progress.complete ? "over" : "on")));
  let stage = $state(untrack(() => progress.stages[0]?.id ?? ""));
  /** The backup chosen; null: the way back. */
  let picked = $state<string | null>(null);
  const wayBack = $derived(backups.find((b) => b.active)?.name ?? backups[0]?.name ?? "");
  const backupName = $derived(picked ?? wayBack);
  // What the fields start with: what the owner keeps (the page is made anew for each workflow).
  let values = $state<Record<string, Record<string, string>>>(
    untrack(() =>
      Object.fromEntries(
        questions.map((q) => [q.id, Object.fromEntries(everyField(q).map((f) => [f.name, f.value || firstOption(f)]))]),
      ),
    ),
  );

  const step = $derived(steps[Math.min(index, steps.length - 1)]!);
  const q = $derived(step.kind === "question" ? step.q : undefined);
  const own = $derived(q ? (values[q.id] ?? {}) : {});

  /** A question's fields and its options' own fields: every name its answer holds. */
  function everyField(each: Question): AskField[] {
    return each.fields.flatMap((f) => [f, ...(f.options ?? []).flatMap((o) => o.fields ?? [])]);
  }

  /** The fields a question shows now: its own, and the chosen option's under it. */
  function shownFields(each: Question): AskField[] {
    return each.fields.flatMap((f) => [
      f,
      ...((f.options ?? []).find((o) => o.value === values[each.id]?.[f.name])?.fields ?? []),
    ]);
  }

  /** Choose a file for a path field: the system's file dialog. */
  async function browse(each: Question, f: AskField): Promise<void> {
    const path = await pickPath({ title: f.label, suggested: values[each.id]?.[f.name] || undefined });
    if (path) values[each.id]![f.name] = path;
  }

  /** A field of options: the first that may be chosen, its answer until the owner chooses another; "" for others. */
  function firstOption(f: AskField): string {
    return f.options?.find((o) => o.available)?.value ?? "";
  }

  /** A field filled in from Settings and shown as such: the kept key. */
  const fromSettings = (f: AskField): boolean => f.setting === "ssh_public_key" && Boolean(f.value);
  const isWifi = $derived(Boolean(q?.fields.some((f) => f.setting?.startsWith("wifi_"))));
  const empty = (each: Question): boolean =>
    each.fields.every((f) => !(values[each.id]?.[f.name] ?? "").trim() && !fromSettings(f) && !f.saved);
  /** A form of checkboxes only: nothing to skip, its answer is each box ticked or not. */
  const choices = (each: Question): boolean => each.fields.length > 0 && each.fields.every((f) => f.choice);

  /** What is wrong with this form's answer, in words; "" when it can go. */
  const wrong = $derived.by((): string => {
    if (!q || q.kind !== "form") return "";
    for (const f of shownFields(q)) {
      if (!f.optional && !f.choice && !(own[f.name] ?? "").trim() && !fromSettings(f) && !f.saved)
        return `${f.label} is needed.`;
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

  /** The main button's words: the answer it gives. */
  const action = $derived.by((): string => {
    if (step.kind === "ready") return from === "on" || !progress.begun ? start : "Start";
    if (step.kind === "start" || step.kind === "backup") return "Next";
    if (q?.kind === "action") return "It's done";
    if (q?.kind === "confirm") return q.accept;
    return q && empty(q) && !choices(q) ? "Skip" : "Next";
  });

  /** The sentence Start agrees to: the headset's own, else one made of the question. */
  const agreement = (c: Question): string => c.consent || `I agree: ${c.title.replace(/[?.]$/, "")}.`;

  /** A backup in a few words: when it was made, and its size. */
  const backupWords = (b: KeptBackup | undefined): string =>
    b
      ? `${new Date(b.made * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })} · ${(b.size / 2 ** 30).toFixed(1)} GiB`
      : "";

  const stageTitle = (id: string): string => progress.stages.find((s) => s.id === id)?.title ?? id;
  const restart = $derived(from === "over" ? (progress.stages[0]?.id ?? "") : from === "stage" ? stage : "");
  const startsWords = $derived(
    !progress.begun
      ? "From the beginning"
      : from === "on"
        ? `Where it stopped: “${progress.next}”`
        : from === "over"
          ? "From the beginning"
          : `From “${stageTitle(stage)}”`,
  );

  /** A question's answer in a few words, for the summary: never a secret's value. */
  function summary(each: Question): string {
    if (each.kind === "action") return "Done";
    if (each.kind === "confirm") return "Agreed";
    if (choices(each))
      return each.fields.map((f) => `${f.label}: ${values[each.id]?.[f.name] ? "yes" : "no"}`).join(" · ");
    if (empty(each)) return "Skipped";
    const words: string[] = [];
    for (const f of shownFields(each)) {
      const value = (values[each.id]?.[f.name] ?? "").trim();
      if (f.secret) {
        if (value || f.saved) words.push(`${f.label.toLowerCase()} ${value ? "given" : "kept"}`);
      } else if (fromSettings(f)) words.push("from Settings");
      else if (f.options?.length) words.push(f.options.find((o) => o.value === value)?.label ?? value);
      else if (value) words.push(value.length > 40 ? `${value.slice(0, 18)}…${value.slice(-14)}` : value);
    }
    return words.join(" · ");
  }

  function answers(): Answers {
    const found: Answers = {};
    for (const each of questions) {
      const given: Record<string, string | null> = {};
      for (const f of everyField(each)) {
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
    if (step.kind === "ready") onstart(answers(), restart, rememberWifi, backupName === wayBack ? "" : backupName);
    else index += 1;
  }

  function back(): void {
    index = Math.max(0, index - 1);
  }

  function change(to: number): void {
    index = to;
  }
</script>

<section class="prepare" aria-label="{eyebrow}: preparing">
  <div class="top">
    <p class="eyebrow">{eyebrow}</p>
    <span class="count">Step {index + 1} of {steps.length}</span>
  </div>
  <div class="dots" aria-hidden="true">
    {#each steps as _, i (i)}<span class:done={i < index} class:now={i === index}></span>{/each}
  </div>

  <form
    class="step {q?.kind ?? step.kind}"
    onsubmit={(e) => {
      e.preventDefault();
      next();
    }}
  >
    {#if q}
      <div class="head">
        <span class="mark"><Icon name={ICONS[q.kind]} /></span>
        <div><h4>{q.title}</h4><p>{q.text}</p></div>
      </div>
      {#if q.kind === "form"}
        <div class="fields">
          {#each q.fields as f (f.name)}
            {#if f.options?.length}
              <div class="choices" role="radiogroup" aria-label={f.label}>
                {#each f.options as o (o.value)}
                  <label class="choice" class:on={values[q.id]![f.name] === o.value} class:off={!o.available}>
                    <input
                      type="radio"
                      name={f.name}
                      disabled={!o.available}
                      checked={values[q.id]![f.name] === o.value}
                      onchange={() => (values[q.id]![f.name] = o.value)}
                    />
                    <span
                      ><b>{o.label}{#if !o.available}<em class="note">{o.note || "Not available"}</em>{/if}</b
                      >{#if o.text}<small>{o.text}</small>{/if}</span
                    >
                  </label>
                  {#if values[q.id]![f.name] === o.value}
                    {#each o.fields ?? [] as s (s.name)}
                      <label class="field sub"
                        ><span>{s.label}{s.optional ? " (optional)" : ""}</span>
                        <span class="pick">
                          <input type="text" autocomplete="off" bind:value={values[q.id]![s.name]} />
                          {#if s.path}
                            <button type="button" class="btn secondary" onclick={() => browse(q!, s)}>Browse…</button>
                          {/if}
                        </span></label
                      >
                    {/each}
                  {/if}
                {/each}
              </div>
            {:else if f.choice}
              <label class="keep">
                <input
                  type="checkbox"
                  checked={values[q.id]![f.name] === "1"}
                  onchange={(e) => (values[q.id]![f.name] = e.currentTarget.checked ? "1" : "")}
                />
                <span>{f.label}</span>
              </label>
            {:else if fromSettings(f)}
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
        {#if isWifi && !empty(q)}
          <label class="keep">
            <input type="checkbox" bind:checked={rememberWifi} />
            <span>Keep it in Settings for later installs</span>
          </label>
        {/if}
        {#if wrong}<p class="wrong"><Icon name="alert" size={13} /> {wrong}</p>{/if}
      {/if}
    {:else if step.kind === "backup"}
      <div class="head">
        <span class="mark"><Icon name="archive" /></span>
        <div>
          <h4>Which backup?</h4>
          <p>The restore writes it to the headset, and it becomes your way back.</p>
        </div>
      </div>
      <div class="choices" role="radiogroup" aria-label="Backup">
        {#each backups as b (b.name)}
          <label class="choice" class:on={backupName === b.name}>
            <input type="radio" name="backup" checked={backupName === b.name} onchange={() => (picked = b.name)} />
            <span
              ><b>{backupWords(b)}</b><small
                >{b.active ? "Your way back now" : "Checked whole before the restore starts"}</small
              ></span
            >
          </label>
        {/each}
      </div>
    {:else if step.kind === "start"}
      <div class="head">
        <span class="mark"><Icon name="restore" /></span>
        <div><h4>Where should it start?</h4>{#if context}<p class:bad>{context}</p>{/if}</div>
      </div>
      <div class="choices" role="radiogroup" aria-label="Where it starts">
        {#if !progress.complete}
          <label class="choice" class:on={from === "on"}>
            <input type="radio" bind:group={from} value="on" />
            <span
              ><b>Go on where it stopped</b><small>From “{progress.next}”, keeping what is done.</small></span
            >
          </label>
        {/if}
        <label class="choice" class:on={from === "over"}>
          <input type="radio" bind:group={from} value="over" />
          <span><b>Start over</b><small>Every stage again.</small></span>
        </label>
        <label class="choice" class:on={from === "stage"}>
          <input type="radio" bind:group={from} value="stage" />
          <span
            ><b>From a stage</b><small>That stage and the ones after it.</small>
            {#if from === "stage"}
              <select bind:value={stage} aria-label="Stage">
                {#each progress.stages as s (s.id)}<option value={s.id}>{s.title}</option>{/each}
              </select>
            {/if}</span
          >
        </label>
      </div>
    {:else}
      <div class="head">
        <span class="mark ready"><Icon name="check" /></span>
        <div><h4>Ready to start</h4><p>It runs by itself from here. Keep the headset connected.</p></div>
      </div>
      <dl class="summary">
        {#each asked as each, i (each.id)}
          <div>
            <dt>{each.title}</dt>
            <dd>{summary(each)}</dd>
            <button type="button" class="link" onclick={() => change(i)}>Change</button>
          </div>
        {/each}
        {#if choosing}
          <div>
            <dt>Backup</dt>
            <dd>{backupWords(backups.find((b) => b.name === backupName))}</dd>
            <button type="button" class="link" onclick={() => change(asked.length)}>Change</button>
          </div>
        {/if}
        <div>
          <dt>Starts</dt>
          <dd>{startsWords}</dd>
          {#if progress.begun}
            <button type="button" class="link" onclick={() => change(asked.length + (choosing ? 1 : 0))}>Change</button>
          {/if}
        </div>
        {#if takes(restart)}<div><dt>Takes</dt><dd>{takes(restart)}</dd></div>{/if}
      </dl>
      {#each consents as c (c.id)}
        <div class="consent" role="note">
          <Icon name="alert" size={16} />
          <p>By clicking {action} below, {agreement(c)}</p>
          {#if c.text}<p class="why">{c.text}</p>{/if}
        </div>
      {:else}
        {#if erases}<p class="erases"><Icon name="alert" size={13} /> This erases the headset.</p>{/if}
      {/each}
    {/if}

    <div class="actions">
      {#if step.kind === "ready" || index === 0}
        <button type="button" class="btn ghost" onclick={oncancel}>Cancel</button>
      {:else}
        <button type="button" class="btn ghost" onclick={back}><Icon name="left" /> Back</button>
      {/if}
      <button
        type="submit"
        class="btn primary"
        class:danger={step.kind === "ready" && consents.length > 0}
        disabled={Boolean(wrong) || (step.kind === "ready" && busy)}>{action}</button
      >
    </div>
  </form>
</section>

<style>
  .prepare {
    display: grid;
    gap: 10px;
    padding: 18px 22px;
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

  .step {
    display: grid;
    gap: 14px;
    padding-top: 6px;
  }

  .head {
    display: flex;
    align-items: flex-start;
    gap: 12px;
  }

  .head > div {
    display: grid;
    gap: 0;
    min-width: 0;
  }

  h4 {
    margin: 0;
    font-size: 16px;
    font-weight: 650;
    line-height: 30px;
  }

  .head p {
    margin: -4px 0 0;
    color: var(--muted);
    font-size: 13px;
    line-height: 1.5;
  }

  .head p.bad {
    color: var(--bad-text);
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

  .mark.ready {
    background: var(--good-bg);
    color: var(--good-text);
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
  .field code,
  .choice select {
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

  .keep input,
  .choice input {
    width: 15px;
    height: 15px;
    accent-color: var(--blue);
    flex-shrink: 0;
  }

  .choices {
    display: grid;
    gap: 8px;
  }

  .choice {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    padding: 10px 12px;
    border: 1px solid var(--line);
    border-radius: 10px;
    cursor: pointer;
  }

  .choice.on {
    border-color: var(--blue);
    background: var(--selected);
  }

  .choice.off {
    cursor: default;
    opacity: 0.65;
  }

  .field.sub {
    margin: -2px 0 2px 37px;
  }

  .pick {
    display: flex;
    gap: 8px;
  }

  .pick input {
    flex: 1;
    min-width: 0;
  }

  .choice .note {
    margin-left: 8px;
    padding: 1px 6px;
    border-radius: 999px;
    border: 1px solid var(--line);
    color: var(--muted);
    font-size: 11px;
    font-style: normal;
    font-weight: 500;
  }

  .choice input {
    margin-top: 3px;
  }

  .choice span {
    display: grid;
    gap: 3px;
    min-width: 0;
  }

  .choice small {
    color: var(--muted);
    font-size: 12px;
  }

  .choice select {
    margin-top: 4px;
    justify-self: start;
  }

  .summary {
    display: grid;
    border: 1px solid var(--line);
    border-radius: 10px;
    overflow: hidden;
  }

  .summary div {
    display: grid;
    grid-template-columns: 9rem 1fr auto;
    align-items: baseline;
    gap: 12px;
    padding: 9px 12px;
    font-size: 13px;
  }

  .summary div + div {
    border-top: 1px solid var(--line);
  }

  .summary dt {
    color: var(--muted);
  }

  .summary dd {
    min-width: 0;
    overflow-wrap: anywhere;
  }

  .consent {
    display: grid;
    justify-items: center;
    gap: 4px;
    padding: 10px 16px;
    border: 1px solid var(--warn-line);
    border-radius: 10px;
    background: var(--warn-bg);
    color: var(--warn-text);
    text-align: center;
    font-size: 13px;
    line-height: 1.5;
  }

  .consent p {
    color: var(--text);
  }

  .consent .why {
    color: var(--muted);
    font-size: 12px;
  }

  .erases {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--warn-text);
    font-size: 12px;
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
    justify-content: flex-end;
    align-items: center;
    gap: 8px;
  }
</style>
