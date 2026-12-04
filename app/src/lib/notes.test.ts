// SPDX-License-Identifier: Unlicense
import { describe, expect, it } from "vitest";
import { blocks, spans } from "./notes";

describe("release notes", () => {
  it("reads paragraphs, headings and lists as GitHub writes them", () => {
    const notes = [
      "The second beta: a headset updates itself.",
      "It runs plugin API 2.0.",
      "",
      "Updates on the headset:",
      "- A release carries a signed update.",
      "- From a computer, `dev stage-update FILE` stages one.",
      "",
      "## 2026.12.0b1 (2026-12-03)",
      "",
      "Known issues: https://github.com/overpressure/overpressure/issues",
    ].join("\n");
    expect(blocks(notes)).toEqual([
      { kind: "paragraph", spans: [{ text: "The second beta: a headset updates itself. It runs plugin API 2.0." }] },
      { kind: "heading", spans: [{ text: "Updates on the headset" }] },
      {
        kind: "list",
        items: [
          [{ text: "A release carries a signed update." }],
          [{ text: "From a computer, " }, { text: "dev stage-update FILE", code: true }, { text: " stages one." }],
        ],
      },
      { kind: "heading", spans: [{ text: "2026.12.0b1 (2026-12-03)" }] },
      {
        kind: "paragraph",
        spans: [
          { text: "Known issues: " },
          {
            text: "https://github.com/overpressure/overpressure/issues",
            href: "https://github.com/overpressure/overpressure/issues",
          },
        ],
      },
    ]);
  });

  it("keeps markup as text: links only to http and https, bold markers dropped", () => {
    expect(spans("**New** [the page](https://example.org) and <b>[x](javascript:alert(1))</b>")).toEqual([
      { text: "New " },
      { text: "the page", href: "https://example.org" },
      { text: " and <b>[x](javascript:alert(1))</b>" },
    ]);
  });

  it("drops emphasis markers of either kind, not a lone star or underscore", () => {
    expect(spans("Its *Skip* and _Later_ buttons, a_b and 2 * 3 * 4.")).toEqual([
      { text: "Its Skip and Later buttons, a_b and 2 * 3 * 4." },
    ]);
  });

  it("ends a list at a paragraph and a paragraph at a list", () => {
    expect(blocks("- one\nafter\n- two").map((b) => b.kind)).toEqual(["list", "paragraph", "list"]);
  });
});
