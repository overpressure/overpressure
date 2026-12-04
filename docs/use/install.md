# Installing

**TL;DR.** Download the overpressure app for your computer, start it, accept the disclaimer and add your headset.
Plug the headset in, open its page and choose **Install**, **Upgrade** or **Restore to stock**. The app asks what
it needs first, then runs a few stages with one button; it backs the headset up before it changes anything, and a
run that stopped goes on where it stopped. What your headset needs and how long it takes is in its README.

> [!WARNING]
> Installing replaces the headset's system, erases its data and ends what is left of its warranty. The installer
> backs your headset up first: keep that backup, it is your way back.

## What you need

- The headset and a USB-C cable that carries data, not only power.
- A computer with Windows, macOS or Linux and an internet connection (the PICO 4 builds its own system through it).
  The disk space and time the install takes are in the headset's README.
- On Linux, your distribution's Android udev rules for USB access to the headset: Arch `android-udev`, Debian
  `android-udev-rules`, Ubuntu `android-sdk-platform-tools-common`. The installer's first stage checks them and says
  what to install ([USB access on Linux](troubleshooting.md#the-headset-is-not-found-on-linux)).
- On Windows, the drivers for the headset's USB modes it lacks; the installer's first stage names any that is
  missing ([USB drivers on Windows](troubleshooting.md#the-headset-is-not-found-on-windows)).
- A laptop on its charger, or with its battery above 30 %, and its lid open during a run.

## Getting the app

Download the app for your computer from [the releases](https://github.com/overpressure/overpressure/releases).
While there is no stable release, the newest is a beta, marked *Pre-release*.

| System | Download | Then |
| --- | --- | --- |
| Windows | `overpressure-app-windows-x86_64.setup.exe` | run it: it installs for your user and needs no administrator rights. Windows' SmartScreen asks once, since the app is signed by no publisher |
| macOS (Apple silicon) | `overpressure-app-darwin-aarch64.dmg` | open it and drag overpressure to Applications. It is not notarized, so the first time macOS asks you to allow it: System Settings, Privacy & Security, *Open Anyway* |
| Linux | `overpressure-app-linux-x86_64.AppImage` | make it executable and start it |

On Debian, Ubuntu, Fedora and their relatives, install it with your package manager instead: apt or dnf then updates
it with the rest of the system. [packages.overpressure.org](https://packages.overpressure.org) has the two lines to
add the repository, for the stable or the beta channel. The releases carry the same packages,
`overpressure-app-linux-x86_64.deb` and `.rpm`.

On a Mac, Homebrew installs it from [overpressure's tap](https://github.com/overpressure/homebrew-tap):
`brew install --cask overpressure/tap/overpressure@beta` for the beta channel; `overpressure/tap/overpressure`
follows stable releases once there is one. The app still updates itself, and its first start asks once, as above.
`brew uninstall --zap` leaves the app's data, with your headset's backups, in place.

The app brings its own Python; nothing else is installed on the computer. Start it as yourself, never as an
administrator or with `sudo`: it refuses to start with those rights, and needs none.

## First start

1. **The disclaimer.** Read and accept it. *Show this on every start* keeps it coming; unticked, it comes back with
   a new overpressure.
2. **Used overpressure before?** On its very first start the app looks for an earlier overpressure folder (from
   before the app, a release's zip unpacked into a folder) in Downloads, on the desktop, in Documents and in your
   home folder. *Bring it over* takes the folder it found, *Choose its folder…* another one, *Start fresh* nothing.
   What comes over: your settings, your headset's backup, what overpressure recorded about the headset, the
   installer's records and the headsets' plugins downloaded there. The backup moves, the rest is copied, nothing in the
   app's data is replaced, and the earlier folder gets a `MOVED.txt` that says where its backup went. *Start fresh*
   is remembered.
3. **Choose your headset.** *+* lists the headsets there are. Choose yours and its plugin's version: the newest
   stable release, the newest beta, or one release. The first time, **Download** fetches the plugin. *Newest stable*
   never takes a beta: a plugin with betas only is downloaded as a beta, and one still in development only as a
   preview of a branch, after a warning.

The app updates itself when a newer release is out ([updating overpressure](app.md#updating-overpressure)).

## Preparing a run

Plug the headset in and open its page. The app looks at the headset without changing it, shows what runs on it and
offers what fits, the recommended one first:

| Workflow | What it does |
| --- | --- |
| **Install** | backs the headset up, then puts the new system on it. Erases the headset |
| **Upgrade** | installs the system of a newer plugin release and keeps your data |
| **Restore to stock** | brings the headset's own system back from the backup |
| **Check** (where the headset has one) | looks at the installed system and changes nothing |

A workflow that changes the headset opens its preparation: one card, a stepper with the headset and the workflow
(*Step 2 of 5*) and a bar of steps. It asks everything first, so the run then goes on without you:

1. **The questions**, one per step: *It's done* for something to do first (plug the headset in), *Next* or *Skip*
   for a form. The Wi-Fi and your SSH key are filled in from Settings; a kept password or key is never shown.
   *Keep it in Settings* keeps the Wi-Fi for the next time. What the look shows already is not asked: a headset
   connected and answering skips *Connect your headset*.
2. **Which system** (when the headset offers more than one): SteamOS by default, as on the Steam Frame. overpressure
   OS, Linux with open-source VR in place of Steam and SteamVR, is listed but cannot be installed yet.
3. **Which backup?** (a restore, when there is more than one of the headset's backups): the way back is chosen first,
   each with its date and size. Another one is checked whole and made the way back before the restore starts.
4. **Where should it start?** (when an earlier run got somewhere), under one sentence on how the last run ended
   (failed and why, stopped, cut off, finished; in which stage): *Go on where it stopped*, *Start over* or *From a
   stage*.
5. **Ready to start**: each answer with *Change*, where it starts, how long it takes and the consent ("By clicking
   Start below, I agree …"), with *Cancel* and *Start* (*Continue* or *Retry* when it goes on). The red start
   button gives the consent.

*Back* sits beside the main button on every step between. What is done is not done again unless its result is
gone.

## During a run

The run page shows what happens now, the stages with their tasks, the time left and *Stop*
([a run](app.md#a-run)). When the headset needs you (plug it in again, its own setup screen), *Your turn* says what
to do; the run goes on by itself once the headset shows it is done.

- **Leave it running.** Leaving the page leaves the run going. Closing the window asks first: *Keep it running*, or
  *Stop and close*.
- **Stopping** is safe: a write to the headset under way finishes first, then the run stops and the page says what
  state the headset is in.
- **The computer stays awake** for the whole run, but closing a laptop's lid still puts it to sleep on Windows and
  macOS: keep it open. The display may turn off.
- **The battery** is checked again before each write to the headset: a laptop that drops below 30 % fails the task
  before it writes. Keep it on its charger.

## At the end

The page shows the headset's own words with *Done* and what it offers next (the PICO 4: *Check the headset*). A run
that failed says why, with *Retry* and, where it helps, *Import backup…*; a stopped one offers *Start again*.
Starting again goes on where it stopped. *Save logs* is on every result ([when something goes
wrong](troubleshooting.md)).

## Upgrading

**Upgrade** puts the system of a newer plugin release on the headset and keeps your data. It builds the same system that was
installed; to change to another one, install again.

## Back to the headset's own system

**Restore to stock** writes the headset's backup back. It needs the backup this computer made at the install, or one
imported from another computer ([backups](app.md#backups)).

**A headset another computer installed**: its recovery system lets in any computer on the cable, its installed
system the SSH keys its installs added: each install and upgrade adds its computer's key and your own, and keeps
the ones before. When it lets this computer in, with this computer's key or your private key in Settings, the app
offers Upgrade, Check and Restore as for a headset it installed itself; otherwise Restore alone. Without a key that
gets in, the restore asks *How should the restore reach the headset?*: your key restarts the headset into its
recovery system, or you start that by hand with the headset's buttons, as the app says. Each needs the headset's
backup: import it from the computer that made it. The headset
turns away a computer whose logins it refused for a while: the app tries a refused key again after 10 minutes, once
it changes or once the headset has restarted.

## In a terminal

Everything the app does, the command line does too: `overpressure install`, `overpressure upgrade` and
`overpressure restore` run the same stages in a terminal and ask through the keyboard
([the command line](../reference/command-line.md)).
