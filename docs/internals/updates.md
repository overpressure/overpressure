# Updates

**TL;DR.** A plugin release carries its update: one file, `CODENAME-VERSION.update.tar`, with the build tree an
install sends, a manifest naming what it installs, and the manifest's Ed25519 signature. Everything the system's
build downloads is pinned by hashes inside the tree, so the signature covers the whole system. The release workflow
makes and signs it with the plugin's key; the headset's recovery checks it with the public key in its image before
it installs anything, then builds the system offline from what is staged, makes the boot image itself and writes
both, the owner's data kept. The installed system's updater finds a newer plugin release on the system's channel
and stages it over the headset's own network; a computer can stage one too.

## What an update holds

| File | What it is |
| --- | --- |
| `tree.tar.gz` | the build tree: overpressure's files and the plugin's that its build reads (its `Profile.build_tree`), as `Recovery.build_tree` sends them for an install, written reproducibly: the same files give the same bytes (entries sorted, one time for all, root's, modes 0644 or 0755, no time in gzip's header) |
| `manifest.json` | the headset and its plugin release (version, build stamp, build time), the overpressure release whose files the tree holds (version, commit), the lowest overpressure release whose recovery installs it, the tree's SHA-256 and size, and the SHA-256 of each kernel file the boot image is made of; its bytes are canonical (keys sorted, one field per line) |
| `manifest.json.sig` | Ed25519 over `manifest.json`'s bytes (64 bytes, OpenSSL's `pkeyutl -rawin`) |

The tree pins the rest: `userspace/packages.json` the packages release by its `SHA256SUMS` (which names every
package and `packages.lock`, Valve's packages by SHA-256), the build host's rootfs by its hash and its python by
`build-host.json`'s lock (`python -m overpressure.prefetch lock-host` writes it; the build installs those files with
`pacman -U`, offline), `kernel.json` the kernel's files. A download that differs from its pin stops the build, as it does in an install.

The tree holds everything a fetch needs: `python -m overpressure.prefetch fetch TREE CACHE` takes the downloads from
the plugin's `headset.json` and its `userspace/packages.json`, `build-host.json` and `prefetch.json` (the extra files
from its pinned commit), the same as a computer's prefetch, so a headset fetches its own update.

## The boot image

The update carries no boot image: the headset makes it, from what it has and what the manifest pins. The
installed system's boot image is the recovery image's header (the headset's `recovery` partition holds the image an
install made it from) with the kernel release's `Image.gz` and device tree (checked against the manifest), and a
command line by the plugin's `boot.json`: the stock words its kernel does not take and the recovery's own dropped,
its words added, within the bootloader's limit. Nothing per unit or per computer goes into it, so the headset and a
computer make the same bytes, with the same code:

```sh
python -m overpressure.kernelimage installed-boot RECOVERY IMAGE_GZ DTB BOOT_JSON OUT
```

## Keys

Each plugin repository has one Ed25519 key. Its private half is the `UPDATE_KEY` secret of the plugin's
repository, which its `release.yml` passes to overpressure's release workflow as `update-key`; its public half is a
file of the plugin's tree, `/etc/overpressure/update.pub` in its recovery image and in its installed system alike. A
new key, or a release that needs a newer recovery
than the one installed, comes from a computer.

## Making one

[headset-release.yml](../../.github/workflows/headset-release.yml)'s `update` job, after the release is made: the
plugin's `overpressure.json` pins the overpressure release its updates ship with (`tag`, `commit`). The job checks
out that commit, puts the tagged files of the plugin into its `devices/`, and runs

```sh
python -m overpressure --device CODENAME update make OUT --key PRIVATE.pem
```

which builds the tree from the plugin's `Headset.update_build()` (interface 2.2), writes the manifest, signs it and
packs the three files; the job attaches the result to the release. A development version (a preview of `main`) is
named as its image names itself, with its commit's time as the development number (`2026.12.0b2.dev202612031154`), so
that a later commit's update is offered to an earlier preview. A plugin without `overpressure.json` has no
updates yet; one with it and without the key fails the job, its release already published.

## Staging one

An update waits on the data partition, in `var/lib/overpressure/update/`:

| Path | What it is |
| --- | --- |
| `manifest.json`, `manifest.json.sig`, `tree.tar.gz` | the release's update, unpacked |
| `kernel/` | the kernel files the manifest names (`Image.gz`, the device tree) |
| `prefetch/` | everything the build downloads, laid out as the build's folder (overpressure.prefetch's layout) |
| `flavour` | the system to build (the one installed) |
| `request` | an install at the recovery's next start, without a key |

The [updater](#the-updater) stages it so. From a computer, while the installed system runs:

```sh
overpressure --device CODENAME dev stage-update CODENAME-VERSION.update.tar [--request]
```

which takes the kernel files from the computer's `out/kernel` (checked against the manifest first) and the
downloads from its prefetch cache.

## The updater

`overpressure-update` in the installed system ([updater.py](../../overpressure/updater.py), which the image installs
there: Python's standard library alone, as root), one step at a time:

| Step | What it does |
| --- | --- |
| `check` | reads the release record (`/usr/lib/overpressure/release.json`: the headset, its plugin release, its flavour, the plugin's repository) and the repository's releases, and offers the newest one newer than the installed release that carries this headset's update: a beta or a preview takes betas and stable releases, a stable release only stable ones. Nothing is downloaded |
| `download` | needs about 20 GB free; downloads the update into `var/lib/overpressure/update.part/` and checks it with the recovery's own `update.sh` before anything of it runs, refuses it when its lowest recovery is newer than the one that built the installed system (`var/lib/overpressure/recovery.json`, which `overpressure-install build` writes from its build-info and a factory reset keeps: a computer installs it then), downloads the kernel files the manifest names from the kernel release its tree pins, each checked, and runs the release's own prefetch from its tree (`python -m overpressure.prefetch fetch`) for the installed flavour. Once whole and checked again it becomes the staged update. A download that stopped goes on where it stopped |
| `install` | needs a staged update that checks, 40 % battery or the cable and about 15 GB free for the build; writes the install request and restarts into the recovery (`systemctl reboot --reboot-argument=recovery`) |
| `status` | prints where it stands, writing nothing: the last step's state, a step whose process is gone as failed, after a restart the staged update as ready |

Each step writes `/run/overpressure/update/status.json` for Overpressure Settings: its state (`checking`,
`available`, `downloading` with its part and bytes, `ready`, `installing`, `idle`, `failed` with the reason in one
line), the installed release and the release on offer (version, title, the notes' first lines, size). A refusal exits
1 with its reason. A step started while another runs is refused and writes nothing; the daily timer's check
(`--scheduled`) leaves the status as it was when it fails, and exits 0 when the feed can't be reached (offline, say),
so that being offline leaves no failed unit. `OVERPRESSURE_UPDATE_FEED` names another
feed of the same form, for development.

Its units are `overpressure-base`'s ([overpressure/packages](https://github.com/overpressure/packages)):
`overpressure-update@check.service`, `@download` and `@install` run a step behind the session (idle I/O), which the
active local session may start without a password (a polkit rule, those three units and nothing else), and
`overpressure-update-check.timer` checks once a day, randomised by up to an hour.

## Installing one

`overpressure-install update apply`, in overpressure's recovery, holding the writer like every write:

1. It refuses below 40 % battery off the cable (the install takes up to 10 minutes, about 6 with everything staged), then checks the staged update as
   `update check` does: the signature, the manifest, the tree, the kernel files. Nothing is written before.
2. It takes the install request, so that a failed install does not start again by itself.
3. It builds the system as an install from a computer does (`build`), from the staged tree, with the manifest's
   build time and stamp, offline: the staged downloads go into place first (`--prefetch`), the installed flavour
   with them. The system's file system goes into `super`.
4. It makes the boot image in the build's host, from the `recovery` partition and the staged kernel files
   ([the boot image](#the-boot-image)), and writes it to `boot`, read back.
5. The staged update and the build's folder go; the data stays. It prints `installed CODENAME VERSION`.

The recovery menu offers *Apply update* while `update check` finds a checked update, and starts it by itself when an
install request waits. *Installing update* ("Keep the headset switched on") shows the build's steps as its progress,
with "This may take up to 10 minutes" below, since its steps take unequal time; *Done* starts the installed system
after a few seconds; a failure shows its reason with *Try again*. Until `super` is written, a failure leaves the
installed system as it was; after it, *Try again* or a computer installs again (one system partition, no rollback).
The recovery's `build-info` names the overpressure release it was made with, which an updater compares with the
manifest's lowest recovery.

## Checking one

On a computer, `overpressure --device CODENAME update check FILE --key PUBLIC.pem`
([update.py](../../overpressure/update.py)). On the headset, the runtime's
[update.sh](../../overpressure/runtime/usr/libexec/overpressure/update.sh) (`update_check DIR KEY [CODENAME]`): the
signature first, then the manifest's format and headset, then the tree's size and SHA-256. Each refusal names its
reason; nothing in the manifest is read before its signature checked.
