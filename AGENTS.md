# AGENTS.md

**overpressure** puts Linux and a SteamOS-compatible system on standalone VR headsets, on Valve's Steam Frame
kernel. The project has three parts: the app (overpressure on the computer: the window, its engine, the command
line), a headset's plugin (its repository and releases, which the app downloads and loads) and the system (what
runs on the headset: the installed system in its flavour, overpressure's recovery, the kernel). "Headset" alone is
the device. This repository is the app and the generic part every plugin builds on: the app (Svelte in Tauri), the
installer's engine, the command line, the build container and the shared formats. Each headset's plugin is its own
repository, `overpressure/<codename>`, dropped into the ignored `devices/<codename>/`; read its `AGENTS.md` before
working on it, for its hard rules and hardware workflow.

| Codename | Headset | Plugin |
| --- | --- | --- |
| phoenix | PICO 4 (2022, Snapdragon XR2) | [overpressure/phoenix](https://github.com/overpressure/phoenix) |
| hollywood | Meta Quest 2 (2020, Snapdragon XR2) | [overpressure/hollywood](https://github.com/overpressure/hollywood) |

The project's rules for issues, documents, code and changes: [docs/develop/conventions.md](docs/develop/conventions.md).

## Setup and commands

Python 3.12 or newer through [uv](https://docs.astral.sh/uv/), from the repository root
([setting up](docs/develop/setup.md)):

```sh
uv sync                                          # the tool, its packages, ruff and ty
uv run python -m unittest                        # every host test, the downloaded plugins' too, in seconds
make lint                                        # ruff format --check, ruff check, ty check (make format fixes)
python scripts/check-docs.py                     # links and anchors, AGENTS.md (--repo DIR another repository)
python scripts/check-private.py --history        # identifiers and vendor data, in every commit
uv run overpressure headset add phoenix          # a plugin's newest stable release into devices/ (--channel beta)
uv run overpressure container run -- make test   # Linux steps and every plugin's shell tests, on any host
cd app && pnpm dev                               # the app in a browser, on its demo engine (pnpm check, pnpm test)
```

Every command: [the command line](docs/reference/command-line.md). Commands that touch a headset ask to accept a
disclaimer: in unattended runs pass `--accept-disclaimer` or set `OVERPRESSURE_ACCEPT_DISCLAIMER=1`. They refuse on
a laptop on battery below 30 %.

## Layout

- `overpressure/`: the generic host package: the command line, the plugin API (`overpressure/api/vN`, with the
  `Headset` class), the installer's engine and the app's server, the build container, the shared formats
  ([the modules](docs/internals/architecture.md#the-modules)).
- `app/`: the app with the bundled engine; its executable is the command line too.
- `devices/<codename>/` (ignored): one headset's plugin, downloaded or a Git clone of its repository, which
  `headset add` never replaces. `tests/`: the host tests. `scripts/`: the checks and `release.py`.
- `docs/`: [use](docs/use/README.md), [internals](docs/internals/README.md), [develop](docs/develop/README.md),
  [reference](docs/reference/README.md).
- Private and generated, ignored: `backup/`, `assets/`, `cache/`, `out/`, `settings.json`, `.env`.

## Hard rules

- **Private data.** Never commit or pass on device data or vendor files: the ignored folders above stay private, so
  do Valve's packages and built userspace archives. No device serials or similar identifiers in code or documents.
- **Hardware needs a recoverable path**, as the plugin's `AGENTS.md` defines it. Ask before the first flash or
  low-level (EDL, bootloader) action of a session.
- **One build at a time:** builds share their build roots and caches; the build container refuses a second.
- **The plugin API stays backwards compatible:** an addition raises the minor in `SUPPORTED`, a break adds
  `overpressure/api/vN` and keeps the old major as adapters
  ([the rules](docs/develop/adding-a-headset.md#the-plugin-api)). A plugin imports overpressure only
  through `overpressure.api.vN`.

## Testing policy

Tests are a maintenance liability unless they provide meaningful regression protection.

- Write the minimum number of tests necessary to verify meaningful behavior.
- Test behavior and contracts, not implementation details.
- Do not test static text, labels, constants, styling, or hardcoded configuration unless explicitly required by a
  specification.
- Do not write tests asserting the absence of intentionally removed features, files, functions, or fields unless
  their absence is an active security or compatibility requirement.
- Remove obsolete tests when their corresponding functionality is intentionally removed.
- Do not test private helpers, trivial getters, or framework functionality without a concrete reason.
- Do not duplicate coverage already provided by existing tests.
- Do not reproduce production logic inside test assertions.
- Do not add tests solely to increase coverage metrics.
- Prefer extending or consolidating existing tests over creating new ones.
- Never remove or weaken tests merely to make a failing build pass.

Before adding a test, answer:

1. What concrete regression would this test detect?
2. Would this regression matter to a user or system consumer?
3. Is this behavior already covered?
4. Would the test survive a behavior-preserving refactor?

If a test cannot be justified, do not write it. Adding zero tests is an acceptable outcome. Before completing a task,
review all new and modified tests and remove unnecessary, redundant, brittle, or obsolete assertions.

## Changes

A branch and a pull request against `main`, titled as a conventional commit; merged by rebase or squash once `ci`
passes and the code owners approved ([conventions](docs/develop/conventions.md#changes)). A change a plugin needs
too lands here first. CI runs each plugin's `main` and its oldest supported release against the change; a
plugin's CI runs against this repository's `main`. Releasing: [docs/develop/releasing.md](docs/develop/releasing.md).
Windows hosts (line endings, Git Bash paths, symbolic links): [setting up](docs/develop/setup.md#on-windows).
