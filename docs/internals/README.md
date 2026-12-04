# Internals

How overpressure works and why: its parts, how it downloads, how the installer's engine runs a plan, how steps and
builds run, and the headset runtime every headset's system shares.

| Document | Contents |
| --- | --- |
| [architecture.md](architecture.md) | the parts, the app and its engine, the bundled engine, the two roots, an earlier overpressure's data, versions, the modules |
| [downloads.md](downloads.md) | plugins in `devices/`, how every download is made and checked, the app's updates |
| [installer.md](installer.md) | the installer's engine: plans and workflows, order and resume, stopping, secrets, a headset another computer installed, backups |
| [steps.md](steps.md) | how a step runs, the build container for Linux-root steps, RAM boot |
| [updates.md](updates.md) | a release's signed update: what it holds, its key, how the release workflow makes it, the installed system's updater that fetches it, and the recovery that checks and installs it |
| [runtime.md](runtime.md) | the headset runtime: overpressure's recovery, the recovery deadline, the installed system's start, storage policy and USB link, kernel command line words |
