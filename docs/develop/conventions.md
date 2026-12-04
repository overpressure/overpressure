# Conventions

**TL;DR.** The rules every overpressure repository follows, for people and coding agents alike. Issues go to the
repository they concern, with a native type, the Priority, Effort and Stage fields and a user story, and stay
current while work touches them. Documents state facts, short, TL;DR first, no work logs. Code matches the code
around it and passes ruff and ty. Changes land by pull request, titled as conventional commits. Each repository's
[AGENTS.md](../../AGENTS.md) (CLAUDE.md is a link to it) says what the repository is and links here.

## Issues

The backlog lives in the GitHub issues of the repository it concerns: a plugin's in its own repository, the app's
and the generic tooling's in overpressure. Every new bug, gap (something unverified or unmeasured) or missing
feature found during work gets an issue there when it is found; search the issues first so that nothing is filed
twice. The project uses no milestones.

- **Type.** The issue's native type, not a label: Bug for defects, Feature for new things, Task for gaps and
  technical work.
- **Priority, Effort and Stage.** The organization's native issue fields, not labels: Priority Urgent, High,
  Medium or Low; Effort High, Medium or Low; Stage (where it stands, public) Backlog, In progress, Waiting,
  Blocked, In review or Awaiting release.
- **Description.** A user story ("As a ... I want ... so that ..."), a "Now:" line with the measured state, and
  short, exact acceptance criteria.
- **Labels.** Only what the type and fields don't say: the area (installer, kernel, graphics, tracking, network,
  power, steam, docs, ...), the host (`linux-host`, `windows-host`, `macos-host`) where it matters, and `gap` for
  something unverified or unmeasured. Link blocking issues as dependencies.

Keeping the issues current is part of the work, not a wrap-up step:

- **Stage.** Backlog when filed; In progress when work starts, back to Backlog when it pauses; Waiting while it
  needs someone outside the project before it can go on (a reporter's answer, data or test, another project's
  maintainer); Blocked while another issue of ours (linked as a dependency) or an upstream fix has to come first;
  In review when only a check by a maintainer, a reporter or on hardware is left; Awaiting release once the fix is
  on `main` and every acceptance criterion is verified. The issue stays open until then: the release workflow
  (`scripts/release.py close`) comments the release on every Awaiting release issue and closes it. An issue closed
  without a change (not planned, a duplicate) closes at once.
- **Comments.** As results come in: what landed (commit), what was measured, which criteria are met and which are
  still open. A partial result keeps the issue open.

## Documents

`docs/` documents a repository in four parts by reader ([docs/README.md](../README.md)): `use/` for owners (plain
words, no source paths or developer commands), `internals/` how it works, `develop/` for contributors, `reference/`
to look facts up. Each folder's `README.md` lists its documents in reading order, in a table. A plugin's documents
are in its own repository, in the same four parts, its overview in its `README.md`, which follows
[the plugins' README template](../reference/headset-readme-template.md).

- **Facts, short, TL;DR first:** what the system is, how it works, how to build, run and verify it, verified
  results and open work.
- **No work logs:** no dated entries, no history of attempts, no evidence file paths, no test counts, no issue
  keys; git history is the log. When a result changes, update the fact in place, and keep the README current.
- **Links stay in their repository:** a link between two repositories is a GitHub URL.
  `python scripts/check-docs.py` checks every link and anchor (`--repo DIR` another repository's), and that
  `CLAUDE.md` is a link to `AGENTS.md`.
- **AGENTS.md** holds what a coding agent needs to start: what the repository is, its commands, its layout in
  short, its hard rules, the testing policy (the same in every repository with tests) and how changes land, with
  links into `docs/` for everything else. It follows [agents.md](https://agents.md); `CLAUDE.md` is a symbolic
  link to it, so both are always the same.

## Code

- **Match the code around you.** Python: standard library, dataclasses, type hints, short docstrings that say why.
  Beyond the standard library only what `pyproject.toml` pins, each imported where it is used with a fallback.
- **Lint.** ruff (line length 120, every rule) and `ty check` pass (`make lint`): full annotations, imperative
  docstrings, exception messages through a variable, keyword-only booleans; a `# ty: ignore[rule]` or
  `# noqa: RULE` names its rule and says why. A new extensionless Python program goes into `[tool.ty.src] include`
  in `pyproject.toml`.
- **Shell scripts** use `set -euo pipefail` and pass shellcheck. **C sources** carry SPDX headers (BSL-1.0 for
  Monado code).
- **Generic or plugin.** Code that only one plugin uses lives in its repository; a format or a helper a second
  plugin needs moves into overpressure with its tests and joins the plugin API (`overpressure/api/`, a new
  minor version: [the plugin API](adding-a-headset.md#the-plugin-api)).
- **Pinned sources.** Pin external sources by commit or hash. Keep patches as `.patch` files next to their recipe,
  and regenerate their `sha256sums` after any change.
- **Tests.** New behaviour gets host tests (fakes for hardware, golden data for protocols).
- **Line endings.** Every repository's `.gitattributes` checks text out with LF; a plugin's `userspace/`,
  `initramfs/` and scripts must stay LF (PKGBUILD checksums depend on it). Python on Windows writes CRLF unless
  told `newline="\n"`.

## Changes

- **Branches and pull requests.** Work on a branch and open a pull request against the repository's default
  branch, titled as a conventional commit (`feat:`, `fix:`, `docs:`, ...); the changelog is generated from them.
  The default branch takes no direct pushes.
- **Merging.** By rebase or squash once the required check `ci` passes and the code owners approved, in every
  repository of the organization ([GOVERNANCE.md](https://github.com/overpressure/.github/blob/main/GOVERNANCE.md)).
  overpressure/linux's layer branches merge with a merge commit, never rebased or force-pushed.
- **A change both sides need** (overpressure and a plugin) lands in overpressure first, keeping the plugin API
  backwards compatible, then in the plugin.
- **Private data never enters a repository:** device identifiers, vendor files, Valve's packages, built
  userspace archives. `python scripts/check-private.py --history` checks a repository's history before a push
  (`--repo DIR` another repository's).
