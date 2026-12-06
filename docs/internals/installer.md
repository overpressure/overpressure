# The installer's engine

**TL;DR.** The installer is one engine for every headset: a headset's plugin gives it a plan, stages of tasks
built on its commands and steps, and the engine runs them in order, records what is done, goes on after a failure where it
stopped, and talks to the app (or a terminal) in events. It is standard library only. A task that writes to the
headset is never cut off, secrets never leave the engine's memory, and only one engine runs at a time. The
headset's backup is checked before and after every move: exported as one file, imported, or chosen among several.

| | |
| --- | --- |
| The engine | [overpressure/install.py](../../overpressure/install.py) |
| A plugin's plan | `Headset.install_plan()`, from the plugin's own module (the PICO 4 plugin's `tooling/installer/install.py`) on the shared building blocks of [overpressure/roles.py](../../overpressure/roles.py) |
| Its commands | `overpressure install`, `upgrade`, `restore`, `backup` ([the command line](../reference/command-line.md#the-installer-and-the-backups)) |
| Its events | [the engine's protocol](../reference/engine-protocol.md#events) |

## Plans and workflows

A plugin's plan comes from `Headset.install_plan()`: stages, each a list of tasks built on its commands and
steps. A plugin without one has no installer (exit status 2).

- **Workflows.** A plugin may give more than the install (`Headset.workflows()`, each a `Workflow`: key, title,
  summary, whether it erases the headset) with their plans (`Headset.plan(key)`); `install --workflow KEY` runs
  one. `upgrade` is `install --workflow upgrade` (a new system, the data kept), `restore` is
  `install --workflow restore` (back to the headset's own system). Before a run, `Headset.workflow_problem(key)`
  may refuse it (exit status 2).
- **Flavours.** The install asks which system the headset gets when its plugin offers more than one
  ([flavours](../develop/adding-a-headset.md#flavours)): SteamOS by default, later overpressure OS. An upgrade
  builds the one installed; another one means installing again.
- **Questions before the start.** The app asks what a workflow needs before it starts (`Headset.questions`) and
  passes the answers on the engine's stdin (`install --early`); a question asked so is not asked again mid-run.

## Order and resume

Tasks run in order; the first failure ends the run.

- **The state** is `out/install/<codename>/state.json` for the install, `out/install/<codename>/<workflow>/state.json`
  for another workflow (`{"schema": 1, "tasks": {ID: {"status": ..., "finished": UTC}}}`, and `"choices"`: what a
  task recorded with `ctx.remember`, never a secret, such as a skipped ask), the tasks' logs beside it.
- **Skipping what is done.** A task done earlier is skipped unless its done check says its result is gone; a done
  check also skips a task whose output is already there (`skipped`). `--restart STAGE` forgets that stage and every
  later one.
- **The end of a workflow.** A finished workflow forgets the other workflows' state and records
  `"completed": {"release": ..., "at": UTC}` in its own. A workflow that changes the headset records its last run
  in `"last"`: `running` with its start while it runs (still there: it was cut off), then the `finished` event's
  fields with when it ended.
- **Another release.** The state records the plugin (`"release"`: its tag and zip, or the development
  checkout); progress another plugin release made starts over, the choices kept, so a changed plan never resumes in the
  middle, and each task's done check skips what is there already.
- **What the headset runs.** `install.installed_release` reads it: the plugin release of its last finished install
  or upgrade (none after a restore).

## Running tasks

- **Child programs** run from the repository root (Linux-root steps in the build container,
  [steps](steps.md#linux-root-steps)); their output, and what a task prints, goes to log events and
  `out/install/<codename>/<task>.log`, so stdout carries only events.
- **Progress.** A task reports how far it is with `ctx.progress`, or its program prints
  [progress lines](../reference/engine-protocol.md#progress-lines); a task without them is shown against its
  estimate.
- **One at a time.** An OS lock on `out/install/lock` keeps a second engine out, whatever its headset.
- **Stopping.** Ctrl-C, a closed stdin or `{"stop": true}` on stdin stop the run wherever it waits: an ask, a wait
  through `ctx.clock` (checked every 0.2 s), a program that does not write (it is ended). A program that writes to
  the headset runs in its own process group and is never cut off: the stop takes effect when it has ended. The
  stopped task is pending again, and `finished`'s `where` says the headset's state.
- **Secrets.** A form's secret values stay in the engine's memory: never in a log, the state, the records, a
  command line (refused), an event or stderr; a program gets them on its stdin only. Text that would carry one
  shows `***`.
- **Records.** What the installer finds out (a headset's serials) it records (`ctx.set_setting`,
  `localconfig.update`: `out/records.json`; the owner's SSH key goes to `settings.json`,
  [settings](../reference/settings.md#settings)).

### Power

Before each task that writes to the headset the engine checks the computer's battery again and fails the task
before its write when it has dropped below the limit (30 %,
[the command line](../reference/command-line.md#before-anything-touches-the-headset)).

### Exit status

| Status | Means |
| --- | --- |
| 0 | finished |
| 1 | failed |
| 2 | a usage error, no installer or a refused workflow |
| 3 | stopped |

## Where the restore starts

The restore decides from what the headset shows, never from what this computer recorded
(`Roles.restore_start_recovery`). Its look runs at the start of every run:

| The headset | The restore |
| --- | --- |
| its stock system answers on adb | only its bootloader goes back |
| in EDL mode | the whole backup over EDL |
| its installed system lets this computer in with none of its keys | [another computer installed it](#a-headset-another-computer-installed) |
| waiting in its bootloader | it is started: the stock system answering adb means only its bootloader goes back, its own system the rows here; back in its bootloader, or nothing within two minutes, and the owner puts it into EDL mode by hand for the whole backup over EDL |
| nothing answers within a minute: not adb, not its own system, not its bootloader, not EDL (a recovery that never comes up on USB, which misc starts at every boot) | the owner puts it into EDL mode by hand, and the whole backup goes back over EDL |
| anything else | the installed system: overpressure's recovery writes the restore |

A run goes on with what an earlier one did only when that run stopped, failed or was cut off after the look, and the
headset is where the restore leaves it: never in an installed system, and in overpressure's recovery only on a route
through it. Its route then stands, and overpressure's recovery starts again where a write through it is left; a run
that goes on in EDL mode (the whole backup, or the stock bootloader first) skips the look, as no recovery answers
there. Anything else says the headset changed since (another install, a restore elsewhere, days later): the look
forgets what earlier runs did after it, and their recorded routes, and decides anew (`Context.stopped_after`,
`Context.forget_after`). The owner's answers stay. A
workflow's first write drops the other workflows' progress, keeping their answers and the record of a finished run:
from then on the headset is where this one leaves it.

## A headset another computer installed

overpressure's recovery takes any computer on the cable, as fastboot does: its root has an empty password, which
ssh's batch mode logs in with when no key gets in (dropbear's `-B`). Only its installed system keeps to keys: those
its installs enrolled. Each install and upgrade adds its computer's key and the owner's own to the keys enrolled
before (`overpressure-install keys`), so none locks another computer out; a formatted data partition starts over.
So the look logs in to a recovery whichever computer installed the headset, also without a key file of this
computer's, and offers what it offers (Install, Restore). An installed system that lets this computer in, with its
own key or the owner's private key (Settings), is upgraded, checked and restored as any other: the look offers all
three, and no record of which computer installed it counts. What the upgrade builds again is the system the headset
says it runs, its flavour, which the look and every login to it record in the work folder (`installed.json`). What
a computer needs for all three is the headset's backup: its identity proves that the headset that answers is this
one, and the upgrade and the restore write from it ([backups](#backups)). An installed system that lets this
computer in with none of its keys gets Restore alone.

The restore writes through overpressure's recovery, as for any other headset. The owner's key gets
into the installed system, which the restore restarts there; without one it asks *How should the restore reach the
headset?* (`roles.reach_ask`): with the owner's key, whose location goes into Settings, or by hand, where the
plugin names the headset's way into the recovery with its buttons (`Roles.RECOVERY_BY_HAND`; the PICO 4: volume up held
while it is switched on), and the restore goes on at the recovery's first login. A headset without that way in
goes into EDL mode by hand, and its whole backup goes back over EDL. The restore needs the headset's backup either
way: imported from the computer that made it ([backups](#backups)).

Every refused login counts against this computer on the installed system (OpenSSH's per-source penalties: 5 s
each, up to 10 min without any connection): the look offers keys it was refused again only after 10 minutes, once
they change, or once the headset has restarted (its SSH port went quiet).

## Backups

### The backup as one file

`backup export FILE` writes the headset's backup (`Headset.backup_set()`: the verified backup folder, the
identity, other files and the settings the way back needs on another computer) as one uncompressed tar
([overpressure/backup.py](../../overpressure/backup.py)), whose partition images are sparse members (GNU's PAX
format 1.0: their zero runs are not stored; tarfile and GNU tar read them back whole):
`overpressure-backup.json` first (schema, headset, folder name, identity, file names, settings, export time), then
the backup under `backup/` and the other files under `files/`. The backup is verified before, the file read back
after; it appears only when both match, never over an existing file.

`backup import FILE` refuses another kind of headset, another headset than this computer's identity, a damaged
file and any file that would replace a different one; a backup already there with the same manifest is kept,
another gets a new folder beside it. The imported backup is verified and its zero runs handed back to the disk as a
new backup's are ([overpressure/holes.py](../../overpressure/holes.py)); `Headset.adopt_backup` records it as the
way back when the headset has none yet (`backup.adopts`), else it stays beside it. An export holds what reaches
overpressure's recovery on the headset: keep it private.

### Several backups

A headset's backups are the folders beside its way back, each with its manifest (`backup.kept`): a new backup or an
import goes into a folder of its own there. `backup use NAME` checks one whole and then has `Headset.adopt_backup`
record it as the way back; another headset's is refused. `backup delete NAME` asks, then deletes one for good;
never the way back, never the headset's only backup. `backup export FILE --name NAME` exports one that is not the
way back.
