<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/overpressure.svg">
    <img src="docs/logo/overpressure-light.svg" width="128" height="128" alt="The overpressure logo: a headset whose two lenses are pressure gauges reading in the red">
  </picture>
</p>

<h1 align="center">overpressure</h1>

<p align="center">
  <b>Linux and a SteamOS-compatible userspace for standalone VR headsets, on Valve's Steam Frame kernel.</b>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a>
  &nbsp;&middot;&nbsp;
  <a href="#headsets">Headsets</a>
  &nbsp;&middot;&nbsp;
  <a href="docs/README.md">Documents</a>
  &nbsp;&middot;&nbsp;
  <a href="docs/develop/adding-a-headset.md">Add a headset</a>
  &nbsp;&middot;&nbsp;
  <a href="https://matrix.to/#/#overpressure:matrix.org">Chat</a>
  &nbsp;&middot;&nbsp;
  <a href="LICENSE">Unlicense</a>
</p>

<p align="center">
  <a href="https://github.com/overpressure/overpressure/releases"><img src="https://img.shields.io/github/v/release/overpressure/overpressure?include_prereleases&amp;label=release&amp;color=2a66ec" alt="Newest release"></a>
  <a href="https://github.com/overpressure/overpressure/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://github.com/overpressure/overpressure/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI on main"></a>
  <a href="https://matrix.to/#/#overpressure:matrix.org"><img src="https://img.shields.io/badge/chat-%23overpressure%3Amatrix.org-2a66ec?logo=matrix&amp;logoColor=white" alt="Chat on Matrix: #overpressure:matrix.org"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Unlicense-2a66ec" alt="License: Unlicense"></a>
</p>

overpressure turns standalone VR headsets into SteamOS headsets: Valve's Steam Frame kernel and VR session
(SteamVR in gamescope) with drivers for each headset's own lenses, cameras, sensors and controllers. Your Steam
library runs on it, Windows games through Proton and FEX, Android games through Valve's Lepton, and PC games over
Steam Link. One installer has the system built from public downloads and puts it on the headset (the PICO 4
builds its own, through your computer's connection); the way back to the headset's own system is one click away.

Each headset has its plugin, a repository of its own with its own releases, dropped into `devices/` of one shared
app: the app downloads the one you choose. The PICO 4 is the first; more are welcome
([adding a headset](docs/develop/adding-a-headset.md), starting from
[the plugin template](https://github.com/overpressure/headset-template)).

> [!WARNING]
> A beta for owners who accept the risk. It replaces the headset's system, erases its data and ends what is left of
> its warranty. The installer backs your headset up first: keep that backup. Not affiliated with Valve or any
> headset's maker.

## Headsets

| Codename | Headset | Status |
| --- | --- | --- |
| [phoenix](https://github.com/overpressure/phoenix) | PICO 4 (2022, Snapdragon XR2) | Installs and runs on the tested unit: both lenses at 90 and 72 Hz, head and controller tracking, the room view, sound, Wi-Fi and Bluetooth, sleep, Steam with Proton and FEX, Android games, Steam Link, the way back to PICO OS. Heavy games run at what the GPU allows ([the session](https://github.com/overpressure/phoenix/blob/main/docs/internals/session.md)) |
| [hollywood](https://github.com/overpressure/hollywood) | Meta Quest 2 (2020, Snapdragon XR2) | In development: nothing to install yet |

Each headset's README says which units and firmware have run it, what it needs and what is open. The project
publishes no image and no vendor file: you build your own from the makers' public downloads.

## Quick start

**You need** the headset and a USB-C cable that carries data, and a computer with Windows, macOS or Linux and an
internet connection (the PICO 4 builds its own system through it). On Linux also your distribution's Android udev
rules (Arch `android-udev`, Debian `android-udev-rules`) for USB access to the headset; the installer's first stage
checks them and says what to install. The disk space and time the install takes are in the headset's README.

1. Download the app for your computer from [the releases](https://github.com/overpressure/overpressure/releases)
   (while there is no stable release, the newest is a beta, marked *Pre-release*): Windows
   `overpressure-app-windows-x86_64.setup.exe` (needs no administrator rights), macOS
   `overpressure-app-darwin-aarch64.dmg` (drag overpressure to Applications; the first time, allow it in System
   Settings, Privacy & Security, *Open Anyway*), Linux `overpressure-app-linux-x86_64.AppImage` (make it
   executable). The app brings its own Python; nothing else is installed on the computer.
2. Start overpressure. On its first start it offers to bring over what an earlier overpressure folder holds: your
   settings, your headset's backup and what the installer knows. It updates itself when a newer release is out.
3. Accept the disclaimer and choose your headset. The first time, **Download** fetches its plugin's newest stable
   release (or a beta, a preview of its development state, an older release) into `devices/`.
4. Choose what to do: **Install**, **Upgrade** or **Restore to stock**. Each is a few stages with one button
   each, and goes on where it stopped when started again.

Step by step: [installing](docs/use/install.md). Stuck, or not sure? [When something goes
wrong](docs/use/troubleshooting.md), or ask in the [Help room](https://matrix.to/#/#overpressure-help:matrix.org)
of the project's Matrix space. A bug goes to the issues of its headset's plugin (the plugin's README says how), with
the logs the app saves (*Save logs*).

## Documents

All of them, every headset's too, as one site with search: [docs.overpressure.org](https://docs.overpressure.org).

| Part | For | Start with |
| --- | --- | --- |
| [Use](docs/use/README.md) | owners | [installing](docs/use/install.md), [the app](docs/use/app.md), [when something goes wrong](docs/use/troubleshooting.md) |
| [Internals](docs/internals/README.md) | how it works | [how overpressure fits together](docs/internals/architecture.md) |
| [Develop](docs/develop/README.md) | contributors | [setting up](docs/develop/setup.md), [adding a headset](docs/develop/adding-a-headset.md), [releasing](docs/develop/releasing.md) |
| [Reference](docs/reference/README.md) | looking a fact up | [the command line](docs/reference/command-line.md), [settings](docs/reference/settings.md), [the plugin API](docs/reference/api.md) |

## For developers

Everything the app does, the command line does too ([the command line](docs/reference/command-line.md)). A
development checkout runs it with [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer, from the repository
root (`uv run overpressure doctor`, `uv run python -m unittest`); the app runs from it with
`cd app && pnpm install && pnpm tauri dev` on its demo engine ([setting up](docs/develop/setup.md)).
`overpressure/` is the generic tool: the installer's engine, the build container, the formats Android-based headsets
share. `devices/<codename>/` holds one headset's plugin each, downloaded or a Git clone of its repository: its plan,
images and drivers. A new headset is a plugin repository of its own and an entry in the catalogue
([adding a headset](docs/develop/adding-a-headset.md)). Device data, vendor files and builds stay in the ignored
`backup/`, `assets/`, `cache/`, `out/`, `settings.json` and `.env`. See [CONTRIBUTING.md](CONTRIBUTING.md) and
[SECURITY.md](SECURITY.md).

## Sponsoring

overpressure is free and made in its contributors' spare time. [GitHub Sponsors](https://github.com/sponsors/overpressure)
is its tip jar: it pays the project's running costs and the next headsets to bring up.

## License

The project's own code is in the public domain ([the Unlicense](LICENSE)). What comes from elsewhere keeps its
license, listed in each repository's THIRD-PARTY.md ([this one's](THIRD-PARTY.md)): the kernel
([overpressure/linux](https://github.com/overpressure/linux)) is under the GPL, the Monado driver
([overpressure/packages](https://github.com/overpressure/packages)) under BSL-1.0.
