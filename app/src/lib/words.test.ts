// SPDX-License-Identifier: Unlicense
import { describe, expect, it } from "vitest";
import { channelName, refusedTip, runTitle, shortSoc, shortVersion, versionLine } from "./words";

describe("short words", () => {
  it("shortens the SoC", () => {
    expect(shortSoc("Qualcomm Snapdragon XR2 (SM8250)")).toBe("Snapdragon XR2");
    expect(shortSoc("")).toBe("—");
  });

  it("shortens what is downloaded", () => {
    expect(shortVersion("release 2026.11.0b1")).toBe("2026.11.0b1");
    expect(shortVersion("preview 2026.12.0 preview from 3 December 2026 (4d8f977)")).toBe("Preview");
    expect(shortVersion("branch feat/assess: 2026.12.0 preview from 3 December 2026 (4d8f977)")).toBe("feat/assess");
    expect(shortVersion("development checkout")).toBe("Checkout");
    expect(shortVersion("")).toBe("—");
  });

  it("says how a support that cannot run here gets going", () => {
    expect(refusedTip("release 2026.11.0b1: it needs headset interface 1.5", "2026.12.0b0")).toBe(
      "This release of its support doesn't run in this overpressure: open it and update to 2026.12.0b0",
    );
    expect(refusedTip("release 2027.1.0: it needs headset interface 3.0", "")).toBe(
      "Doesn't run in this overpressure: release 2027.1.0: it needs headset interface 3.0",
    );
  });

  it("makes a tile's version line", () => {
    expect(channelName("beta")).toBe("Beta");
    expect(versionLine("release 2026.11.0b1", "beta")).toBe("2026.11.0b1 · Beta");
    expect(versionLine("development checkout", "")).toBe("Checkout");
  });

  it("names a run by its workflow", () => {
    expect(runTitle("install")).toBe("Installing overpressure");
    expect(runTitle("other")).toBe("other");
  });
});
