// SPDX-License-Identifier: Unlicense
import { describe, expect, it } from "vitest";
import type { RunEvent } from "./protocol";
import {
  LOG_LINES,
  apply,
  clock,
  duration,
  elapsed,
  initial,
  overall,
  runLeft,
  stageStatus,
  when,
} from "./run";

const RUN = "run-1";

function plan(): RunEvent {
  return {
    run: RUN,
    event: "plan",
    headset: { codename: "phoenix", name: "PICO 4" },
    workflow: "install",
    stages: [
      {
        id: "a",
        title: "A",
        summary: "",
        tasks: [
          { id: "a1", title: "A1", estimate: "", seconds: null, writes: false },
        ],
      },
      {
        id: "b",
        title: "B",
        summary: "",
        tasks: [
          { id: "b1", title: "B1", estimate: "", seconds: null, writes: true },
          { id: "b2", title: "B2", estimate: "", seconds: null, writes: false },
        ],
      },
    ],
  };
}

describe("a run's state", () => {
  it("follows a task of parts: the part under way, its own fraction, the task's across them", () => {
    const state = initial(RUN);
    const parted = plan();
    if (parted.event !== "plan") throw new Error("a plan");
    parted.stages[1]!.tasks[0]!.parts = [
      { title: "Send", estimate: "about 1 min", share: 0.25 },
      { title: "Build", estimate: "about 3 min", share: 0.75 },
    ];
    apply(state, parted);
    const task = state.stages[1]!.tasks[0]!;
    expect([task.part, task.partFraction]).toEqual([0, null]);
    apply(state, {
      run: RUN,
      event: "task",
      stage: "b",
      task: "b1",
      status: "running",
    });
    apply(state, {
      run: RUN,
      event: "progress",
      task: "b1",
      fraction: 0.125,
      text: "sending",
      part: 0,
      part_fraction: 0.5,
    });
    expect([task.part, task.partFraction, task.fraction]).toEqual([
      0, 0.5, 0.125,
    ]);
    apply(state, {
      run: RUN,
      event: "progress",
      task: "b1",
      fraction: 0.25,
      text: "building",
      part: 1,
      part_fraction: null,
    });
    expect([
      task.part,
      task.partFraction,
      task.fraction,
      task.progress,
    ]).toEqual([1, null, 0.25, "building"]);
    // Running again: from its first part.
    apply(state, {
      run: RUN,
      event: "task",
      stage: "b",
      task: "b1",
      status: "running",
    });
    expect([task.part, task.partFraction]).toEqual([0, null]);
  });

  it("shows an instruction until the engine says it is done, and never after the end", () => {
    const state = initial(RUN);
    apply(state, plan());
    apply(state, {
      run: RUN,
      event: "instruct",
      id: "replug",
      task: "a1",
      title: "Plug it in again",
      text: "Unplug it.",
    });
    expect(state.instruct).toEqual({
      id: "replug",
      title: "Plug it in again",
      text: "Unplug it.",
    });
    apply(state, {
      run: RUN,
      event: "instruct",
      id: "replug",
      task: "a1",
      done: true,
    });
    expect(state.instruct).toBeNull();
    apply(state, {
      run: RUN,
      event: "instruct",
      id: "edl",
      task: "a1",
      title: "EDL",
      text: "Hold both.",
    });
    apply(state, {
      run: RUN,
      event: "finished",
      status: "stopped",
      task: "a1",
    });
    expect(state.instruct).toBeNull();
  });

  it("takes the plan and starts at nothing done", () => {
    const state = initial(RUN);
    apply(state, plan());
    expect(state.headset).toBe("PICO 4");
    expect(overall(state)).toMatchObject({ fraction: 0, stage: 0 });
    expect(stageStatus(state.stages[0]!)).toBe("pending");
  });

  it("counts each stage as an equal part, a running task by its reported fraction", () => {
    const state = initial(RUN);
    apply(state, plan());
    apply(state, {
      run: RUN,
      event: "task",
      stage: "a",
      task: "a1",
      status: "done",
    });
    apply(state, {
      run: RUN,
      event: "task",
      stage: "b",
      task: "b1",
      status: "running",
    });
    apply(state, {
      run: RUN,
      event: "progress",
      task: "b1",
      fraction: 0.5,
      text: "half",
    });
    const now = overall(state);
    expect(now.fraction).toBeCloseTo(0.5 + 0.5 * 0.25);
    expect(now.stage).toBe(1);
    expect(now.task?.id).toBe("b1");
    expect(stageStatus(state.stages[1]!)).toBe("active");
  });

  it("does not count a running task without a fraction", () => {
    const state = initial(RUN);
    apply(state, plan());
    apply(state, {
      run: RUN,
      event: "task",
      stage: "a",
      task: "a1",
      status: "running",
    });
    apply(state, {
      run: RUN,
      event: "progress",
      task: "a1",
      fraction: null,
      text: "part 3",
    });
    expect(overall(state).fraction).toBe(0);
    expect(overall(state).task?.progress).toBe("part 3");
  });

  it("ignores another run's events and keeps the last log lines", () => {
    const state = initial(RUN);
    apply(state, { run: "run-2", event: "log", task: "x", line: "other" });
    for (let n = 0; n < LOG_LINES + 10; n++)
      apply(state, { run: RUN, event: "log", task: "x", line: `l${n}` });
    expect(state.log).toHaveLength(LOG_LINES);
    expect(state.log[0]).toMatch(/^\d\d:\d\d:\d\d  l10$/);
  });

  it("stamps each log line with the engine's time and starts the clock at the plan", () => {
    const state = initial(RUN);
    const at = new Date(2026, 10, 29, 21, 4, 7).getTime();
    apply(state, {
      run: RUN,
      event: "log",
      task: "x",
      line: "hello",
      time: at / 1000,
    });
    expect(state.log[0]).toBe("21:04:07  hello");
    expect(clock(at)).toBe("21:04:07");
    apply(state, {
      run: RUN,
      time: at / 1000,
      event: "plan",
      headset: { codename: "c", name: "C" },
      workflow: "w",
      stages: [],
    });
    expect(state.started).toBe(at);
    expect(elapsed(247_000)).toBe("4:07");
    expect(elapsed(3_753_000)).toBe("1:02:33");
  });

  it("clears the ask when the run finishes", () => {
    const state = initial(RUN);
    apply(state, {
      run: RUN,
      event: "ask",
      id: "x",
      kind: "confirm",
      title: "T",
      text: "",
      accept: "Yes",
      decline: "No",
    });
    apply(state, {
      run: RUN,
      event: "finished",
      status: "stopped",
      task: null,
    });
    expect(state.ask).toBeNull();
    expect(state.finished?.status).toBe("stopped");
  });
});

describe("the time a run has left", () => {
  it("adds the estimates of what is not done, a running task by what of it is left", () => {
    const state = initial(RUN);
    const timed = plan();
    if (timed.event !== "plan") throw new Error("a plan");
    timed.stages[0]!.tasks[0]!.seconds = 120;
    timed.stages[1]!.tasks[0]!.seconds = 600;
    timed.stages[1]!.tasks[1]!.seconds = 60;
    apply(state, timed);
    expect(runLeft(state)).toEqual({ seconds: 780 });
    apply(state, {
      run: RUN,
      event: "task",
      stage: "a",
      task: "a1",
      status: "done",
    });
    apply(state, {
      run: RUN,
      event: "task",
      stage: "b",
      task: "b1",
      status: "running",
    });
    apply(state, {
      run: RUN,
      event: "progress",
      task: "b1",
      fraction: 0.5,
      text: "writing",
    });
    expect(runLeft(state)).toEqual({ seconds: 360 });
    expect(duration(runLeft(state))).toBe("about 6 min");
  });

  it("counts a task without an estimate as no time, and says nothing when nothing is known", () => {
    const state = initial(RUN);
    const timed = plan();
    if (timed.event !== "plan") throw new Error("a plan");
    timed.stages[1]!.tasks[0]!.seconds = 600; // the others have none: a question, a short check
    apply(state, timed);
    expect(duration(runLeft(state))).toBe("about 10 min");
    const none = initial(RUN);
    apply(none, plan());
    expect(duration(runLeft(none))).toBe("");
    expect(duration({ seconds: 30 })).toBe("under a minute");
    expect(duration({ seconds: 4800 })).toBe("about 1 h 20 min");
    expect(duration({ seconds: 3600 })).toBe("about 1 h");
  });
});

describe("when", () => {
  const now = new Date(2026, 10, 28, 15, 0);
  const at = (d: Date) => d.toISOString();
  const time = (d: Date) =>
    d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  it("says today, yesterday, or the date, with the time", () => {
    const today = new Date(2026, 10, 28, 9, 5);
    const yesterday = new Date(2026, 10, 27, 23, 50);
    const earlier = new Date(2026, 10, 3, 18, 40);
    expect(when(at(today), now)).toBe(`today at ${time(today)}`);
    expect(when(at(yesterday), now)).toBe(`yesterday at ${time(yesterday)}`);
    expect(when(at(earlier), now)).toMatch(/^on .*3.* at /);
    expect(when(at(new Date(2025, 0, 2, 8, 0)), now)).toContain("2025");
    expect(when("nonsense", now)).toBe("");
  });
});
