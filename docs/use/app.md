# The app

**TL;DR.** The overpressure app is how you use overpressure: it downloads your headset's plugin, looks at the
headset when you plug it in, offers what fits (install, upgrade, restore, check), runs it with one button and
shows how far it is, keeps your headset's backups and saves the logs for a bug report. Your data lives in a folder
of its own that an update or an uninstall never touches. The app updates itself when a newer release is out.
Installing step by step: [installing](install.md).

## The window

The top bar holds the way back, where you are as breadcrumbs ending in the page's heading, GitHub and the
settings; the window's title bar names overpressure. Every page works in light and dark and down to the app's
smallest window. Tiles stay plain: details are in tooltips and small badges, which show when you point at them or
reach them with the keyboard.

## Welcome

The disclaimer, with *Show this on every start*. Unticked, it comes back with a new overpressure. On the very first
start the app then offers to bring over an earlier overpressure folder ([first start](install.md#first-start)).

## Headsets

The headsets on this computer as tiles with their pictures, a newer plugin release marked, and a search once there
are several. *+* adds one from the list of headsets with its plugin's version: the newest stable, the newest beta or
one release. Folded away under *Developer options*, *A branch* takes the newest commit of one of its plugin
repository's branches, `main` first (a preview of its development state, untested). A headset in development has
only branches, after a warning.

## A headset's page

A compact header shows the headset's picture, one line of facts with its plugin's version, *Update plugin to …* when there
is a newer plugin release, and *Change plugin version*.

**The look.** A headset that can look at itself asks to be plugged in first. The look changes nothing: it shows
what runs on the headset (*Connected:* and the headset's name, with a dot while it is there and a spinner while it
looks again) and offers the workflows that fit, the recommended one first. *Show every action* skips the look,
and beside *Actions* adds those that do not fit, marked so.

**Workflows** (install, upgrade, restore, check, as the headset offers them) are tiles: an icon and a name, what it
does in its tooltip, badges for erasing the headset and for why it cannot run now. A workflow that changes the
headset, or one that ran before, opens its preparation first; one that only looks starts at once
([preparing and running](install.md#preparing-a-run)).

**Tools** are tiles too: *Backups*, *Save logs* and *Advanced mode*.

## A run

One column, read from the top.

- **The status card** names what happens now (the running task, its progress in words), the stage
  (*Stage 2 of 4*), a bar split into the stages, the share done, the time left (from the plan's estimates) and
  *Stop*.
- **Your turn.** When you have something to do with the headset on the way (plug it in again, the headset's own
  setup), *Your turn* comes right under it with what to do and a spinner: nothing to press, the run goes on once the
  headset shows it is done, and the card says *Waiting for you*. A question that was not answered before the start
  comes there too, its first field taking the keyboard.
- **The stages**, every one in order with its mark (done, under way, failed or its number) and its time. The stage
  under way, or the one that failed, is open with its tasks: a spinner on the running one, its own bar along the
  row's foot (moving to and fro while how far is unknown), and the notes it left. Any other stage opens with a
  click. There are two levels only, stages and tasks: a task in several parts shows as one task with one bar
  across them, and a task that only takes an answer you gave before the start is not listed, its notes going under
  the status card.
- **The end.** The status card turns into the result: the headset's own words with *Done* and what it offers next
  (the PICO 4: *Check the headset*), or why it failed with *Retry* and, where offered, *Import backup…*, or
  *Stopped* with *Start again*; each with *Save logs*, the same file as the headset page's. *Retry* and *Start
  again* take the same answers again (kept in the app's memory only).
- **The log** is folded away at the bottom, with *Copy*.

Leaving the page leaves the run going; the status bar leads back to it and says when the run waits for you.

## Backups

*Backups* lists the headset's backups on this computer, the newest first, each with its date and size; the way
back (the one a restore writes) and another headset's are marked.

| To | What happens |
| --- | --- |
| *Use* one | checks another of the headset's backups whole, with a bar, and then makes it the way back |
| export one | writes it as one checked file, for another computer or safekeeping |
| *Import…* | adds such a file to this computer, checked; it becomes the way back only when the headset has none yet |
| *Delete* one | asks first, then deletes a backup for good; refused for the way back and for the headset's only backup |

An exported backup holds what reaches the headset's recovery system: keep it private.

## Save logs

*Save logs* writes one zip with what overpressure recorded about the headset, for a bug report
([saving the logs](troubleshooting.md#saving-the-logs)).

## Advanced mode

The headset's steps by group (a drop-down in a narrow window), a step's parameters with *Browse…*, its command line
with *Copy*, *Run* (a step that writes to the headset asks first) or *Stop*, and its output; and the dependency
checks (*Check dependencies*). A headset without an installer opens in Advanced mode only.

## Settings

The gear's menu. Each setting is kept at once.

| Setting | What it is |
| --- | --- |
| Appearance | system, light or dark |
| The disclaimer on every start | shows it each time the app starts |
| Your SSH key | your own public key, which the installed system then also accepts (*Choose…*, *Remove*; a file that is no public key is refused) |
| Your private key | where your private key file is (*Choose…*, *Remove*; a `.pub` file is refused). Only its location is kept: the file is never read or copied. With it the app reaches, upgrades and checks a headset another computer installed |
| Wi-Fi | the network the installs set up on the headset (*Keep*, *Forget*). The password is never shown again: on Windows it is encrypted for your user, elsewhere the file is yours alone |
| The data folder | where your data lives (*Open*) |
| About | the version that runs (*Copy*, for a bug report), and *Check for updates*: a newer overpressure shows there with *Update*, also one you skipped |

### Your data

The app keeps your settings, your headsets' backups, downloads and records in its data folder, which an update or
an uninstall never reaches:

| System | The data folder |
| --- | --- |
| Windows | `%LOCALAPPDATA%\overpressure-data` |
| macOS | `~/Library/Application Support/overpressure` |
| Linux | `~/.local/share/overpressure` (under `$XDG_DATA_HOME` when it is set) |

## Dialogs and waits

What must not be left half-way runs in a dialog that cannot be closed while it runs (no close button, Escape does
nothing), with its bar and, at the end, how it ended and *Close*: a plugin's update or another version, *Save
logs*, the backups' export, import and check, *Import backup…* after a failed run, and bringing an earlier
overpressure's data over. An error or a warning is a dialog closed with *OK*: a workflow that cannot start now,
something that did not work. A short confirmation (*copied*) shows in the status bar.

Every wait shows that something runs: what can be measured with a bar (downloads, the backup's export and import,
bringing an earlier overpressure's data over), what cannot with a spinner beside its words (a look, a search, an
answer from the network, preparing a workflow, a stop that waits for a write).

## Closing the window

Closing the window while a run or a job is under way asks first: *Keep it running*, or *Stop and close* (a write to
the headset under way finishes first). A second click on the window's close button closes it whatever the page
does.

## Updating overpressure

On each start, once the disclaimer is accepted, the app looks for a newer overpressure and opens its dialog, and the
top bar shows *App update available!* until it is installed. The dialog shows the release's notes and *Update and
restart*, which waits until nothing runs, downloads the update with its progress, checks it, installs it (on Windows
without questions) and restarts. Your data stays where it is. *Later* asks again on the next start; *Skip this
version* stops the dialog and the top bar's badge for that version, until a newer one comes. Settings › About still
shows a skipped version with *Update*, and its *Check for updates* (also in the gear's menu) looks again.
Installed with apt or dnf, the app offers no update of its own: your package manager updates it with the rest of the
system.

overpressure comes in three channels, as each headset's plugin does:

| Channel | Version | Where |
| --- | --- | --- |
| stable | `2026.12.0` | the release GitHub marks *Latest*, once there is one |
| beta | `2026.12.0 beta 3`, a pre-release | the newest release marked *Pre-release* |
| preview | `main`, the development state | a development checkout |

A stable app takes stable releases only; a beta takes betas too, and a stable release once it is the newest.

## Updating a headset's plugin

A headset's plugin follows the channel you downloaded it from: *Update plugin to …* on its page offers a newer release
on it (for a branch, its newer commit). *Change plugin version* takes another release of its plugin. A
release chosen by its version stays as it is: it gets no updates. A release this overpressure cannot run is listed
with the reason, and the channels take the newest that runs.

This updates the app's copy of the plugin. The headset's installed system gets it with *Upgrade*, or, on a headset
whose system has the updater, by itself over its own network: the PICO 4 in Overpressure Settings → Updates
([the PICO 4's updates](https://github.com/overpressure/phoenix/blob/main/docs/use/using.md#updates)).

## The command line

Everything the app does, the command line does too: the app's executable started with words in a terminal, such as
`overpressure doctor` (on Windows the installer puts `overpressure` on your `PATH`). How to start it on each system
and every command: [the command line](../reference/command-line.md).
