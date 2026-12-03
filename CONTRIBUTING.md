# Contributing

Welcome. Two things help most right now: a new headset, and reports from other units of a supported one (so far
everything has run on one PICO 4).

To talk first, about a headset you'd like to bring or a change you have in mind: the
[Development room](https://matrix.to/#/#overpressure-dev:matrix.org) on Matrix. Decisions are made in issues and
pull requests.

## A new headset

overpressure is built for more than one headset: the app, the installer's engine, the build container and the formats
Android-based headsets share are generic, and a headset is a repository of its own with its plan, images and
drivers, dropped into `devices/`. [docs/develop/adding-a-headset.md](docs/develop/adding-a-headset.md) walks through it; open an
issue early, so the generic parts can grow where your headset needs them.

## A bug

Open an issue with the bug template in the repository it concerns: a headset's system, drivers or install
steps in its own ([the PICO 4's](https://github.com/overpressure/phoenix/issues/new/choose)), the app, the
command line or the generic tooling here. Attach the headset's support bundle (the PICO 4's:
`overpressure dev support-bundle`). Its identifiers are masked, and it is plain text: read it first.

## A change

- A larger change starts with an issue or a word in the Development room, before the code: a new feature or
  component, and any change to overpressure's recovery on the headset, the installer's writes or the headset interface.
  A pull request that arrives without that and does not fit the project's direction is closed without a review.
  Fixes and small changes need no announcement.
- Work on a branch and open a pull request against `main` of the repository you change (this one, or a
  headset's such as [overpressure/phoenix](https://github.com/overpressure/phoenix)), titled as a conventional
  commit; it is merged by rebase or squash, and `main` takes no direct pushes. CI has to pass: here the host
  tests on Linux with Python 3.12 (the app's) and 3.13 and on Windows and macOS with 3.12, the command line's
  Rust on all three, `make lint` (ruff and ty through uv:
  [docs/develop/setup.md](docs/develop/setup.md#lint-and-tests)), shellcheck, the link check, the private-data scan, and the tests
  of each headset's `main` and of its oldest supported release against the change; a headset's CI runs its
  own tests, lint and checks against this repository's `main`.
- A change both need lands here first, keeping the headset interface backwards compatible
  ([the rules](docs/develop/adding-a-headset.md#the-headset-interface)), then in the headset.
- [docs/develop/conventions.md](docs/develop/conventions.md) holds the project's rules, for people and agents alike:
  issues, documents, code style, changes. [AGENTS.md](AGENTS.md) and each headset's say what a repository is and
  how to work on it.
- Use conventional commits (`feat:`, `fix:`, `docs:`); the changelog is generated from them.
- New behaviour gets host tests, with fakes for hardware.
- Your contribution goes out under the license of what it changes: the Unlicense unless the folder says otherwise
  (each repository's THIRD-PARTY.md).

## What never enters the repository

- Serials, MAC addresses, Steam IDs, network names and other identifiers.
- Vendor files and vendor data: firmware, Valve's packages, panel commands, sensor settings. They come from the
  public downloads at build time (the PICO 4's:
  [docs/internals/distribution.md](https://github.com/overpressure/phoenix/blob/main/docs/internals/distribution.md)).
- Code copied from other projects without a license that allows it.

`python scripts/check-private.py` looks for identifiers, vendor register tables and binary files (`--repo
devices/<codename>` in a headset's repository).

## Safety

Anything writing to a headset needs a recoverable path, as the headset's AGENTS.md defines it. Don't add a firmware,
panel or model to the verified list before the whole path has run on it. Never send OTA or firmware commands to a
controller, the station or the MCU: their frames come from allowlists.
