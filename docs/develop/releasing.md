# Releasing

**TL;DR.** overpressure and each headset are released apart, each from its own repository by a pushed,
annotated tag that is the release's calendar version (`2026.12.0`, a beta `2026.12.0b3`): a GitHub release with
its notes and, for overpressure, the app for each system; a headset's with its source zip and SHA-256; nothing
uploaded by hand. An owner downloads overpressure's app; it downloads the headset's release
([headsets in devices/](../internals/downloads.md#headsets-in-devices)). This page is overpressure's release and
the [versions across the project](#versions-across-the-project); a headset's release is in its repository (the
PICO 4's: [docs/develop/releasing.md](https://github.com/overpressure/phoenix/blob/main/docs/develop/releasing.md)).

## Versions

Calendar versions, as Home Assistant's ([overpressure/version.py](../../overpressure/version.py)):

| | Version | Example |
| --- | --- | --- |
| Stable | `YYYY.M.PATCH`: the year, the month without a leading zero, that month's releases counted from 0 | `2026.12.0`, then `2026.12.1` |
| Beta | the coming release with `bN`, from `b0` | `2026.12.0b0`, `2026.12.0b1`, then `2026.12.0` |
| `main` between releases | the next one as a development version | `2026.12.0.dev0`, `2026.12.0b2.dev0` |
| A preview (a download of `main`, a checkout) | that development version with its commit's time (UTC) as the development number | `2026.12.0.dev202612031154` |

These strings are valid Python versions as they stand: `pyproject.toml`, a headset's `headset.json`, the tags, the
logs and the command line use them (the machine spelling). The window, release titles, the README and Save logs…
show them in the display spelling: *2026.12.0*, *2026.12.0 beta 3*, *2026.12.0 preview from 3 December 2026
(4d8f977)*. `overpressure --version` gives both and the commit. A beta series keeps its name until its
release, also across a month's end. The channel follows from the version: `bN` is a beta (a GitHub pre-release), a
development version a preview, anything else stable.

The releases before the switch (`v1.0-beta` to `v1.0-beta.4`) keep their tags; they sort before every calendar
version, so the catalogue and `headset update` take the calendar ones as newer.

A headset's version is its own, in its `headset.json`; the image it builds reports both (the PICO 4's
`/usr/share/pico4/version`). Which overpressure runs a headset release is its `api`, the headset interface
(`MAJOR.MINOR`, [the headset interface](adding-a-headset.md#the-headset-interface)): a release keeps every headset
release it ran before running; an addition to the interface raises its minor in `SUPPORTED`; a break adds a major
and keeps the old one as adapters; only a major change of the interface retires one (`RETIRED`, with the last
overpressure version that ran it). A headset release's notes name the oldest overpressure release that runs it.

## Versions across the project

| Kind | Repositories | Version | Consumed |
| --- | --- | --- | --- |
| Product | overpressure, each headset | `YYYY.M.PATCH[bN]`, the tag the version itself | downloaded by owners, by channel (stable, beta, preview) |
| Component | [overpressure/packages](https://github.com/overpressure/packages), [overpressure/builder](https://github.com/overpressure/builder) | `YYYY.M.PATCH`, the next free patch of the month, tagged by its release workflow | pinned: a headset pins the packages by tag and commit, overpressure the build image by tag and digest |
| Kernel | [overpressure/linux](https://github.com/overpressure/linux) | `<headset>/<kernel line>-N` (`phoenix/7.2-6`) | pinned by a headset by tag and commit |
| Interface | overpressure's headset interface | `MAJOR.MINOR` (`api` in `headset.json`) | checked by the catalogue |
| Unversioned | headset-template, brand, .github | none | by commit |

A package's own version (`pkgver`, `pkgrel` in overpressure/packages) rises whenever its contents change, which
that repository's CI enforces.

## Changelog

What changed is in each release's notes and in the `CHANGELOG.md` inside its zip, both generated from the
conventional commits by [git-cliff](https://git-cliff.org/) as [cliff.toml](../../cliff.toml) sets it up: features
and fixes by their subjects, everything else as a count (`python scripts/release.py notes TAG`). Both name the
contributors: each feature and fix the account that opened its pull request, and the pull request (a commit's own
name and address may belong to no GitHub account), each release everyone whose pull requests it brings. The names
come from GitHub, with the release workflow's token; without one (`GH_TOKEN`, a local run) they are left out. The changelog
starts at the first release, whose entry is its tag's own words. A beta's notes list what changed since the
release before it; a stable release's what changed since the stable release before it (or the first release),
its betas included. What the next release brings:

```sh
uvx git-cliff@2.14.2 --unreleased
```

## A release

A pushed tag makes the release; nothing is uploaded by hand.

1. **Ready.** Everything is on `main`, CI is green (each headset's `main` and its oldest supported release too,
   which the `headsets` job runs against it), and no issue the release depends on is open.
2. **The version.** `python scripts/release.py bump beta` (or `stable`) writes the release's version into
   `pyproject.toml` and `uv.lock` and prints it: a new beta series takes this month and its first free patch, a
   running one its next `bN`, and `stable` the running series' release. That change goes to `main` by pull request,
   like every change.
3. **The headsets.** Each supported headset has a published release (a beta at least; *Newest stable* never takes
   a beta, so a headset with betas only is downloaded as a beta, and one without any release only as a preview of
   a branch), and that release runs its checklist with this commit (the
   PICO 4's: [its releasing page](https://github.com/overpressure/phoenix/blob/main/docs/develop/releasing.md)).
4. **The tag.** An annotated tag on that commit of `main`, named exactly as the version: its first line the
   release's title, the rest the release's own words, the checklist's results and what is known not to work.
   Then push it.

   ```sh
   git tag -a 2026.12.0b0 -F tag-message.md
   git push origin 2026.12.0b0
   ```

5. **CI** ([.github/workflows/release.yml](../../.github/workflows/release.yml), on GitHub, for tags of the form
   `YYYY.…`):
   - runs every check of [ci.yml](../../.github/workflows/ci.yml) on the tagged commit, the private-data scan over
     the whole history among them, unless the same tree passed already (on its pull request or on `main`): CI runs
     once per content. The headsets' checks run again in any case, against each headset's `main` and oldest
     supported release as they are now;
   - refuses a tag that is not annotated, not on `main`, not a calendar release, or another version than
     `pyproject.toml`'s (`python scripts/release.py check TAG`);
   - writes the notes and `CHANGELOG.md` (`python scripts/release.py notes TAG`, [Changelog](#changelog)), and
     scans both for private data before anything is published;
   - creates the GitHub release titled by the tag's first line, with the notes, as a pre-release for a beta.
   - then closes the issues the release brings: every open issue whose Stage is Awaiting release gets a comment
     linking the release and is closed as completed (`python scripts/release.py close TAG --repo OWNER/NAME`,
     `--dry-run` lists them; [conventions](conventions.md#issues)). A failure there leaves the release published.
   - builds [the app](#the-app) for Windows, macOS and Linux and attaches it with its updater's manifest.
   - then submits the Windows installer to [winget](#winget) and the Linux .deb to [the AUR](#the-aur).

   No headset, image, package or vendor file is attached: the installer downloads the headset's release, and
   everything is built from public downloads on the owner's computer or the headset.

6. **The next version.** Right after the release, `python scripts/release.py bump next` writes the next
   development version (after `2026.12.0b0`, `2026.12.0b1.dev0`; after `2026.12.0`, `2026.12.1.dev0`), by pull
   request: a preview of `main` then says so (`overpressure --version`, the app) and is never taken
   for the release.

## The app

After the release, CI builds the app on each system with its bundled engine (`pnpm bundle`, with
[tauri.release.json](../../app/src-tauri/tauri.release.json) and the release's version in semver, `2026.12.0-beta.3`)
and attaches each system's update file, signed, with the updater's manifest `overpressure-app.json`
([scripts/app-manifest.py](../../scripts/app-manifest.py)):

| System | Runner | Update file | The installer people download |
| --- | --- | --- | --- |
| Windows x86-64 | `windows-latest` | `overpressure-app-windows-x86_64.setup.exe` | the same file (per-user NSIS) |
| macOS arm64 | `macos-latest` | `overpressure-app-darwin-aarch64.app.tar.gz` | `overpressure-app-darwin-aarch64.dmg`, the app to drag to Applications |
| Linux x86-64 | `ubuntu-22.04` | `overpressure-app-linux-x86_64.AppImage` | the same file, and `overpressure-app-linux-x86_64.deb` and `.rpm` for apt and dnf |

The .deb and .rpm are what [packages.overpressure.org](https://github.com/overpressure/repository) serves to apt and
dnf, signed there with the repository's key. A beta's .deb carries Debian's spelling of its version,
`2026.12.0~beta.3`, so that dpkg sorts it below `2026.12.0` (the .rpm has it from Tauri); an app installed from either
leaves its updates to the package manager.

The app is signed by no publisher on either system: Windows' installer has no Authenticode signature, and the macOS
app is signed ad hoc (`signingIdentity "-"` in [tauri.conf.json](../../app/src-tauri/tauri.conf.json), every program and
library of its engine too, `scripts/bundle-app.py`) and not notarized. macOS then opens it once its owner allows it
(Privacy & Security, *Open Anyway*), not calling it damaged; Windows' SmartScreen asks once. A system whose build fails
is left out of the manifest; a release without the manifest offers the installed app
no update ([the app's updates](../internals/downloads.md#the-apps-updates)). The build signs with the updater's key, the secret
`TAURI_SIGNING_PRIVATE_KEY` (with `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`); the app checks each download against its
public half, `plugins.updater.pubkey` in [tauri.conf.json](../../app/src-tauri/tauri.conf.json), which it was built
with, and refuses a file signed for another version than the manifest names (`requireSignedVersion`). Without the
secret CI builds no app, and a build with an empty `pubkey` cannot update itself. The key is made once, by an owner of
the repository, and kept apart from it:

```sh
cd app && pnpm tauri signer generate -w ~/.tauri/overpressure-updater.key
```

Its `.pub` file's text goes into `pubkey` by pull request; the private key and its password become the repository's
secrets. A lost key cannot be replaced for the apps already installed: they then take the next release only from
its page.

A failed check stops the release before anything is published. Fix it on `main`, then delete the tag
(`git push origin :refs/tags/2026.12.0b0` and `git tag -d 2026.12.0b0`) and tag the fixed commit. Only a tag that
never got a release is deleted: a published version never moves.

## winget

Each release's Windows installer becomes a new version of two packages in
[microsoft/winget-pkgs](https://github.com/microsoft/winget-pkgs): `overpressure.overpressure.beta` follows every
release, `overpressure.overpressure` only the stable ones. A beta is never a version of `overpressure.overpressure`.
Their version is the one the installer gives Windows (`2026.12.0-beta.3`), which winget sorts below `2026.12.0`.
[winget.yml](../../.github/workflows/winget.yml) runs after the app's files are attached:
[komac](https://github.com/russellbanks/Komac), pinned and checked against its published SHA-256, writes the new
version from the package's previous one (`komac update`) and opens the pull request at winget-pkgs. Microsoft's checks
and moderators merge it; until then `winget` offers the version before.

The pull requests come from the fork of the machine account `overpressure-goggles`, which is not a member of the
organization. Its classic token (`public_repo` and `workflow`) is the secret `WINGET_TOKEN` of the repository's
environment `winget`, which only tags `20*` and `main` may use; the organization refuses classic tokens, so it
reaches nothing of ours. It expires after a year: a new one replaces the secret.

`gh workflow run winget.yml -f tag=TAG` shows what a release would submit (a dry run); `-f dry-run=false` submits it,
for a release whose submission failed or came before this workflow.

A package's first version is made once, by hand, as komac only asks for what it can't take from an earlier one; until
it exists, winget.yml skips the package with a warning. With [komac](https://github.com/russellbanks/Komac) installed
and signed in to GitHub (`gh auth token` as its token), for the beta package:

```sh
komac new overpressure.overpressure.beta --version 2026.12.0-beta.1 \
  --urls https://github.com/overpressure/overpressure/releases/download/2026.12.0b1/overpressure-app-windows-x86_64.setup.exe \
  --package-locale en-US --publisher overpressure --publisher-url https://overpressure.org/ \
  --publisher-support-url https://github.com/overpressure/overpressure/issues --author overpressure \
  --package-name "overpressure beta" --package-url https://overpressure.org/ \
  --license Unlicense --license-url https://github.com/overpressure/overpressure/blob/main/LICENSE \
  --short-description "Installer for SteamOS on standalone VR headsets" \
  --release-notes-url https://github.com/overpressure/overpressure/releases/tag/2026.12.0b1 \
  --token "$(gh auth token)"
```

Its questions: install modes interactive, silent and silent with progress; upgrade behaviour install; no success
codes, commands, protocols, file extensions or copyright. The stable package's first version is the same with
`overpressure.overpressure`, the stable release, `--package-name overpressure` and `--moniker overpressure`.

## The AUR

Each release's Linux .deb becomes a new version of two packages in the [AUR](https://aur.archlinux.org/):
`overpressure-beta-bin` follows every release, `overpressure-bin` only the stable ones. Both provide and conflict
with `overpressure`, so only one is installed. [app/aur/PKGBUILD](../../app/aur/PKGBUILD) unpacks the .deb, whose
app knows it came from a package and leaves its updates to pacman; its `pkgver` is the tag, which pacman sorts below
the release it leads to (`2026.12.0b3` before `2026.12.0`). [aur.yml](../../.github/workflows/aur.yml) runs after the
app's files are attached, in Arch's own image: it gives the PKGBUILD the release's name, version and GitHub's SHA-256
of the .deb, lets makepkg write its `.SRCINFO`, and pushes both to the package's AUR repository, whose first push
creates the package.

It pushes with the SSH key of the project's AUR account, the secret `AUR_SSH_KEY` of the repository's environment
`aur`, which only tags `20*` and `main` may use; the AUR's host key is pinned in the workflow.
`gh workflow run aur.yml -f tag=TAG` shows what a release would push (a dry run); `-f dry-run=false` pushes it, for a
release whose push failed or came before this workflow.
