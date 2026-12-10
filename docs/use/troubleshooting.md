# When something goes wrong

**TL;DR.** The app says what state the headset is in and what to do next; starting the run again goes on where it
stopped. `overpressure doctor` lists what this computer lacks, with a fix for each. *Save logs* writes one zip for
a bug report, with your headset's serial numbers masked. Ask in the [Help
room](https://matrix.to/#/#overpressure-help:matrix.org) of the project's Matrix space, and report a bug in the
issues of its headset's plugin with that zip attached. Your headset's own way out (which buttons to hold) is in its README.

## Starting again

A run that failed, stopped or was cut off is not lost. The result says why it ended and what state the headset is
in. *Retry* or *Start again* runs it again with the same answers; opening the workflow again asks *Where should it
start?* and offers *Go on where it stopped*. What is done is not done again unless its result is gone. A stop never
cuts off a write to the headset: it finishes first.

## Saving the logs

*Save logs* (on the headset's page and on every run's result) writes one zip:

- which overpressure, which release of the headset's plugin and which system this computer runs;
- what the installer recorded about the headset: each step's log and every workflow's state;
- the logs of the evidence folders those name (`out/cycle-...`), where a stopped step's programs say why, without
  the images and readbacks beside them;
- the headset's own files, such as its tools' logs.

Nothing is sent anywhere.

Your headset's serial numbers, your home folder and what else the headset names as private are masked in every
text file. The zip is plain text: read it before you share it. In a terminal: `overpressure support-bundle FILE`.

## Asking for help

Questions and quick help: the [Help room](https://matrix.to/#/#overpressure-help:matrix.org) and your headset's
room in the project's Matrix space. A bug goes to the issues of its headset's plugin (the plugin's README says
how), with the logs attached; a bug in the app or the command line to
[overpressure's issues](https://github.com/overpressure/overpressure/issues). A security problem is reported
privately ([SECURITY.md](../../SECURITY.md)).

## Checking this computer

In a terminal:

```sh
overpressure doctor
```

lists what this computer must have for the headset, grouped by what each part is needed for, with a fix for
anything missing: the headset's USB access (on Linux the udev rules, on Windows the drivers), its USB network link,
OpenSSH. It only looks: it installs and changes nothing. It ends with an error while something needed is missing.
The installer's first stage runs the same checks. On Windows the installer puts `overpressure` on your `PATH`; on
macOS and Linux start the app's executable with the word `doctor`
([starting it](../reference/command-line.md#starting-it)).

## Common problems

### The headset is not found on Linux

Linux lets a program open the headset's USB device only through a udev rule. Install your distribution's Android
udev rules, then run `sudo udevadm trigger` (or plug the headset in again):

| Distribution | Package |
| --- | --- |
| Arch | `android-udev` |
| Debian 13 | `android-udev-rules` |
| Ubuntu | `android-sdk-platform-tools-common` |

Where the package lacks one of the headset's modes (Ubuntu 24.04's lacks PICO OS), or no package is known, the
doctor and the installer give the rule to add. The installer checks the headset itself before it sends anything to
it and stops with the same fix.

A headset that offers a drive over USB needs one rule more, or its USB network may never come up; the doctor checks
it and gives the rule to add (the PICO 4 offers no such drive).

### The headset is not found on Windows

Windows needs a driver for the headset's fastboot and EDL modes. Without one the headset is on the bus, listed with
error 28, but nothing can talk to it. The doctor and the installer's first stage name a
missing driver before the headset leaves its own system, and the installer stops with the driver to install
instead of waiting. overpressure installs no driver itself.

### A download fails

A short outage is tried again for two minutes, so a failure that comes through is real: the message names the
address and the reason (the server's answer, a certificate problem, a name that does not resolve, a timeout or the
connection). Certificates are checked by your system's own verifier, as your browser does. Try again later, or ask
in the Help room with the message.

### "Runs on its battery"

Commands that touch the headset refuse to start on a laptop running on its battery below 30 %, and a run fails a
task before it writes when the battery drops below that. Plug the charger in and start again.

### "Administrator rights"

overpressure refuses to start as an administrator (Run as administrator on Windows, `sudo` or root on Linux and
macOS): start it normally. It needs no such rights, and what it writes would otherwise belong to the administrator.

### The computer went to sleep

overpressure keeps the computer awake while a run goes on, but closing a laptop's lid still puts it to sleep on
Windows and macOS. Open it, then start the run again: it goes on where it stopped.

### "Another build is running"

Only one build runs at a time on a computer. Let it finish, or stop it, then start again.

### "The backup is missing"

A restore needs the headset's backup on this computer. When it is not there, the run fails with *Import backup…*
beside *Retry*: import the backup file you exported, from this computer's or another computer's app
([backups](app.md#backups)).

### A headset another computer installed

The app upgrades and checks it as its own once the headset lets this computer in: with your own SSH key, given to
the install, and your private key's location in Settings. Without them it offers Restore alone, which reaches the
headset's recovery system, open to any computer on the cable, by the headset's buttons
([back to the headset's own system](install.md#back-to-the-headsets-own-system)). Each needs the headset's backup:
import it from the computer that made it first. After refused logins the headset's installed system
turns this computer away for up to 10 minutes; the app tries a refused key again after that, or once the headset
has restarted.

### The restore asks for EDL mode by hand

When the headset answers on no link for a minute (no PICO OS, no recovery or installed system, no bootloader), the
restore asks you to put it into EDL mode by hand and writes the whole backup back over EDL. Switch it off, hold both
volume buttons and plug the USB cable in; the screen stays dark.

### "This overpressure cannot run it"

A plugin release made for a newer overpressure is listed with that reason. Update overpressure, or choose
another release of the headset's plugin; a release only an older overpressure runs names the last version that did.

### macOS or Windows warns about the app

The app is signed by no publisher. On macOS allow it once: System Settings, Privacy & Security, *Open Anyway*. On
Windows SmartScreen asks once.

### The app does not update itself

The app updates from overpressure's own releases. When it says that it cannot update itself, take the newest
release from [its page](https://github.com/overpressure/overpressure/releases) and install it as the first time
([getting the app](install.md#getting-the-app)); your data stays in its own folder.
