# CLAUDE.md

Guidance for working in this repository: **overpressure**, Linux and a SteamOS-compatible
userspace on standalone VR headsets, on Valve's Steam Frame kernel. This repository is the generic
host tooling and serves every headset. Each headset is its own repository, `overpressure/<codename>`,
with its own releases, dropped into the git-ignored `devices/<codename>/`. The PICO 4 is the first;
new headsets are welcome.

**Before working on a headset, read its `devices/<codename>/CLAUDE.md`**: its status, its hard
rules (what must never be written, what crashes its kernel) and its hardware workflow.

| Codename | Headset | Repository | Guidance |
| --- | --- | --- | --- |
| phoenix | PICO 4 (2022, Snapdragon XR2) | [overpressure/phoenix](https://github.com/overpressure/phoenix) | [CLAUDE.md](https://github.com/overpressure/phoenix/blob/main/CLAUDE.md) |
| hollywood | Meta Quest 2 (2020, Snapdragon XR2) | [overpressure/hollywood](https://github.com/overpressure/hollywood) | [CLAUDE.md](https://github.com/overpressure/hollywood/blob/main/CLAUDE.md) |

**A development checkout** of a headset is a Git clone in its folder, which `headset add` never replaces:

```sh
git clone https://github.com/overpressure/phoenix devices/phoenix
```

Its changes are commits in its own repository, by pull request there. A change both sides need lands
here first, keeping the headset interface backwards compatible
([docs/develop/adding-a-headset.md](docs/develop/adding-a-headset.md#the-headset-interface): an addition raises the minor in
`SUPPORTED`, a break adds `overpressure/api/vN` and keeps the old major as adapters), then in the headset,
which imports overpressure only through `overpressure.api.vN`. CI checks both ways: this
repository's `headsets` job runs each headset's `main` and its oldest supported release against the change,
and a headset's CI runs against this repository's `main`.

## Backlog

The backlog lives in the GitHub issues of the repository it concerns: a headset's in its own
repository, the app's and the generic tooling's here. Every new bug, gap
(something unverified or unmeasured) or missing feature found during work gets an issue there, in
the active milestone, when it is found; search the issues first so that nothing is filed twice.

- **Type.** The issue's native type, not a label: Bug for defects, Feature for new things, Task
  for gaps and technical work.
- **Priority, Effort and Stage.** The organization's native issue fields, not labels: Priority Urgent,
  High, Medium or Low; Effort High, Medium or Low; Stage (where it stands, public) Backlog, In
  progress, Waiting, Blocked, In review or Awaiting release.
- **Description.** A user story ("As a ... I want ... so that ..."), a "Now:" line with the
  measured state, and short, exact acceptance criteria.
- **Labels.** Only what the type and fields don't say: the area (installer, kernel, graphics,
  tracking, network, power, steam, ...), the host (`linux-host`, `windows-host`, `macos-host`) where
  it matters, and `gap` for something unverified or unmeasured. Link blocking issues as dependencies.

Keeping the issues current is mandatory whenever work touches one, not a wrap-up step:

- **Stage.** Backlog when filed; In progress when work starts, back to Backlog when it pauses;
  Waiting while it needs someone outside the project before it can go on (a reporter's answer, data
  or test, another project's maintainer); Blocked while another issue of ours (linked as a
  dependency) or an upstream fix has to come first; In review when only a check by the user, a
  reporter or on hardware is left; Awaiting release once the fix is on `main` and every acceptance
  criterion is verified. The issue stays open until then: the release workflow
  (`scripts/release.py close`) comments the release on every Awaiting release issue and closes it.
  An issue closed without a change (not planned, a duplicate) closes at once. Check the stages of
  all issues the work touched before ending a task.
- **Comments.** As results come in: what landed (commit), what was measured, which criteria are
  met and which are still open. A partial result keeps the issue open.

## Documentation

`docs/` documents the generic tool in four parts by reader ([docs/README.md](docs/README.md)): `use/` for owners
(plain words, no source paths or developer commands), `internals/` how it works, `develop/` for contributors
(adding a headset, releasing), `reference/` to look facts up (the command line, settings, the headset interface
[api.md](docs/reference/api.md)); each folder's `README.md` lists its documents in reading order. Each headset's
documents are in `devices/<codename>/docs/`, in the same four parts, its overview in its `README.md`. Documents
state facts, short, with a TL;DR first: what the system is, how it works, how to build, run and
verify it, verified results and open work. No work logs: no dated entries, no history of
attempts, no evidence file paths, no test counts, no issue keys; git history is the log. When a
result changes, update the fact in place, and keep each headset's README current.
`python scripts/check-docs.py` checks every link and anchor (`--repo devices/<codename>` a headset's); a
link may not leave its repository, so links between this repository and a headset's are GitHub URLs.

## Layout

- `overpressure/`: the generic host package (Python 3.12+, which the app carries): the command line, the
  `Headset` interface, the installer's engine and the app's server, the build container, the shared formats. Its
  module map: [docs/internals/architecture.md](docs/internals/architecture.md#the-modules).
- `app/`: the app (Svelte in Tauri) with the bundled engine; its executable is the command line too
  (`app/src-tauri/src/cli.rs`; on Windows the console twin `app/src-tauri/cli`, on the user's PATH).
- `devices/<codename>/` (ignored): one headset, downloaded (`overpressure headset add`)
  or a clone of its repository: `headset.json`, `tooling/` (its Python package with `HEADSET`), its
  images' sources and recipes, `scripts/`, `tests/`, `docs/`, `env.example`, `README.md`, `CLAUDE.md`,
  `device.mk`. `overpressure/catalogue.py` lists the headsets there are.
- `tests/`: host tests of the generic package. `scripts/`: the repositories' checks
  (`check-private.py`, `check-docs.py`, `run-shellcheck.py`, each with `--repo DIR` for a headset's;
  `release.py`; `api-reference.py`, which writes [docs/reference/api.md](docs/reference/api.md) from the code: rerun it when a module of
  the headset interface changes, a test fails until then).
- Private and generated, ignored: `backup/`, `assets/`, `cache/`, `out/`, `settings.json`, `.env`.

## Commands

```sh
uv run overpressure headset add phoenix --channel beta  # a headset's newest beta into devices/ (stable: never a beta)
uv run overpressure headset update phoenix     # what its recorded channel offers now, when newer
uv run python -m unittest                                # every host test (generic and each headset's), seconds
make lint                                         # uv run: ruff format --check, ruff check, ty check
make format                                       # uv run: ruff format, ruff check --fix
uv run overpressure doctor                     # what this host lacks for the headset, with fixes
uv run overpressure container pull             # the build image (overpressure/builder), where the builds' Linux side runs
uv run overpressure [--device CODENAME] steps  # a headset's steps and their command lines
uv run overpressure container run -- make test # also each headset's shell tests, on any host
cd app && pnpm dev                                # the app's front end in a browser with the demo engine (pnpm check, pnpm test)
cd app && pnpm bundle --bundles nsis              # the Windows installer with the bundled engine and the command line's twin
```

Commands that touch the headset show the disclaimer and ask y/n first: in unattended runs pass
`--accept-disclaimer` (anywhere) or set `OVERPRESSURE_ACCEPT_DISCLAIMER=1`. They also refuse on a
laptop on battery below 30 %, and keep the computer awake until they end (`overpressure/awake.py`,
[docs/reference/command-line.md](docs/reference/command-line.md#before-anything-touches-the-headset)). Each headset's
CLAUDE.md lists its build and hardware commands.

## Hard rules (every headset)

- **Private data.** Never commit or redistribute device data or vendor files: `backup/`,
  `assets/`, `out/`, `cache/`, `settings.json` and `.env` are ignored on purpose. Valve's packages and the
  built userspace archives are private too. Docs and code must not contain device serials or similar
  identifiers; overpressure records them in `out/records.json`, a developer's own go into `.env`. `python scripts/check-private.py --history` before a push
  (`--repo devices/<codename> --history` for a headset's).
- **Hardware actions need a recoverable path**, as each headset's CLAUDE.md defines it. Ask
  the user before the first flash or low-level (EDL, bootloader) action in a new conversation.
- **Never run two builds at once**: they share their build roots and caches.

## Environment quirks (Windows host)

- **Builds.** The builds' Linux side runs only in the build container (Docker or Podman must be
  running): `overpressure container run -- ...` from the repository root, which it sees
  at `/work`; build roots live in its `/var/tmp` volume. One build at a time: a second is refused.
- **MSYS paths.** From Git Bash, export `MSYS_NO_PATHCONV=1`. Otherwise `/abs/paths` in
  arguments and environment values become `C:/Program Files/Git/...`.
- **Backslashes.** Commands sent through the Bash tool collapse `\\` to `\` (also `\n` in a
  heredoc's Python string), and some heredocs fail to parse at all. Write such files and scripts
  with the file tools, or build backslashes with `chr(92)`.
- **CRLF.** Python on Windows writes CRLF unless `newline="\n"`; a headset's `userspace/`,
  `initramfs/` and scripts must stay LF (PKGBUILD checksums depend on it). Each repository's
  `.gitattributes` checks them out with LF; a clone made before its `.gitattributes` existed keeps CRLF
  until its files are checked out again.
- **Python on PATH** is 3.11, below overpressure's 3.12: run everything through `uv run` (its environment
  has 3.12 or newer). A scratch folder holding a file named like a standard module (`xml.py`)
  shadows it for scripts run from there.
- **PowerShell.** Run project PowerShell scripts with `pwsh` (7): Windows PowerShell 5.1 aborts
  on native stderr.

## Conventions

- **Match the code around you.** Python: standard library, dataclasses, type hints, short
  docstrings that say why. Beyond the standard library only what `pyproject.toml` pins: `brotli`,
  `pyusb` with `libusb-package` and `truststore`, each imported where it is
  used with a fallback. Every download goes through `overpressure/web.py`. ruff (line length 120, every rule) and `ty check` pass (`make lint`): full
  annotations, imperative docstrings, exception messages through a variable, keyword-only
  booleans; a `# ty: ignore[rule]` or `# noqa: RULE` names its rule and says why. A new
  extensionless Python program goes into `[tool.ty.src] include` in `pyproject.toml`. Shell scripts use
  `set -euo pipefail`. C sources carry SPDX headers (BSL-1.0 for Monado code).
- **Generic or headset.** Code that only one headset uses lives in its repository; a format or a
  helper a second headset needs moves into `overpressure/` with its tests and joins the headset
  interface (`overpressure/api/`, a new minor version).
- **Pinned sources.** Pin external sources by commit or hash. Keep patches as `.patch` files
  next to their recipe, and regenerate their `sha256sums` after any change.
- **Tests.** New behaviour gets host tests (fakes for hardware, golden data for protocols).
- **Commits.** Conventional commits (`feat:`, `docs:`, ...) on a step branch. `main` changes only by pull
  request, merged by rebase or squash once its required checks pass and its code owners approved; every
  repository of the organization has that rule, a headset's too
  ([GOVERNANCE.md](https://github.com/overpressure/.github/blob/main/GOVERNANCE.md)). A pull request that needs
  no review merges with `gh pr merge --auto --rebase`; while `core` has one member, an owner merges their own
  that needs one with `gh pr merge --admin --rebase` once its checks pass (the green `ci` stays required).
  linux's layer branches merge with `--merge --admin` by their team. Commit and push only when asked. Remote:
  `origin`.
