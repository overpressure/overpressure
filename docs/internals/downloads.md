# Plugins, downloads and updates

**TL;DR.** overpressure holds no headset's plugin: each is its own repository with its own releases, downloaded
into `devices/<codename>/`, checked against its published SHA-256 and its `headset.json`, and refused when it was
made for a plugin API version this overpressure cannot run. Every download goes through one module that verifies TLS with
the system's own verifier, tries a short outage again and says why a failure failed. The app updates itself from
overpressure's own releases, each update file checked against the key the app was built with.

## Plugins in devices/

overpressure holds no headset's plugin. Each is its own repository (`overpressure/<codename>`) with its own releases,
dropped into the ignored `devices/<codename>/`; [overpressure/catalogue.py](../../overpressure/catalogue.py)
lists the headsets there are and their plugins. `overpressure headset add` downloads one by channel, version or branch
([the commands](../reference/command-line.md#plugins)); the app's *+* does the same.

- **A release** is the tag's source zip, checked against its published SHA-256 (a preview of a branch has none),
  unpacked into a new folder and checked against its `headset.json` before it replaces what was there.
- **Its record.** `devices/<codename>/.release.json` records which it is: its tag, its channel (a preview's branch
  too) and its zip's SHA-256, or that it was asked for by version (pinned).
- **Updates.** `headset update` and the headset page follow the recorded channel: a newer release on it (for a
  preview, another commit of its branch) is an update; a pinned release has none.
- **A development checkout**, a Git clone of the plugin's repository in its folder, is never replaced: Git updates
  it.
- **The plugin API.** `headset.json` names the interface the release was made for (`api`, `MAJOR.MINOR`,
  [the plugin API](../develop/adding-a-headset.md#the-plugin-api)). `headset releases` marks each
  release this overpressure cannot run, with the reason, and the channels take the newest that runs. The registry
  loads only a plugin this overpressure runs; `overpressure devices` lists the others as refused, with the reason
  (update overpressure, use an older one, or download another release).

The plugins are downloaded into the data root and found only there: they name their files relative to it
([two roots](architecture.md#two-roots)).

## Downloads

Every download of overpressure and its plugins (the host tools, the plugins' releases, Alpine's packages, the
stock OTA, a plugin's kernel and packages) goes through [overpressure/web.py](../../overpressure/web.py):

- **TLS** is verified by the system's own verifier through truststore, as pip does: CryptoAPI on Windows, the
  Security framework on macOS, OpenSSL with the system's roots on Linux. Python's own verifier on Windows trusts
  only the roots already in Windows' store, while Windows fetches a missing root the first time it needs one;
  GitHub's download hosts end at roots a computer may not have fetched yet (ISRG Root YR under ISRG Root X1,
  Sectigo's E46 under USERTrust ECC), and those downloads failed with "unable to get issuer certificate". Without
  truststore (a development checkout without its packages) Python's own verifier runs; `doctor` says which one.
  Every certificate is verified either way.
- **A short outage** is tried again for two minutes, 2 s apart at first and up to 30 s: a failed or dropped
  connection, TLS, a name that doesn't resolve, and the answers 408, 429 and 5xx. Each try again is logged with its
  reason; any other answer fails at once.
- **A failure says why**: the URL and the HTTP status, the certificate's problem, the name, the timeout or the
  connection.
- **A vendor's archive in ranges** ([overpressure/payload.py](../../overpressure/payload.py)): a connection the
  server ends in the middle of a range keeps what came and asks for the rest; only tries that bring nothing count
  against the five attempts (PICO's CDN ends connections a few megabytes into a range).
- **Mirrors**: a catalog build may list `mirrors`, the same archive on the vendor's other hosts. `ota.fastest`
  reads 4 MB from the archive's middle on each, for at most 15 s, leaves out a host that answers with another size
  or not at all, and takes the fastest; what comes from it is checked as from any other (each member's CRC-32, and
  pins where a plugin has them). A host is fast for an archive its edge has cached: PICO's US host gave 16 to
  22 MB/s for one, under 1 MB/s for one it had not served.
- **Pinned files** (a plugin's loader, say: `ota.PinnedMember`) may have several sources: the zip that holds them
  on the vendor's hosts and elsewhere (`mirrors`), and the file itself (`copies`). Each is probed with 1 MB, for at
  most 15 s; a source that doesn't answer, or a copy of another size, is left out. The rest are read fastest
  first, each checked by its pinned size and SHA-256 (a zip's member by its CRC-32 too): a source that fails or
  gives another file is left out for the run and the next one is read, and only when none gives the file does the
  download fail, each source's reason in the log. As the pins decide, a source may be plain HTTP: a vendor's
  host whose certificate has expired still serves the same file that way.

The pinned host tools come the same way, each archive checked by its SHA-256
([host tools](../reference/settings.md#host-tools)).

## The app's updates

On each start, once the disclaimer is accepted, the engine looks for a newer overpressure release that carries the
app ([overpressure/appupdate.py](../../overpressure/appupdate.py)): the newest on this one's channel, where a stable
app takes stable releases only and a beta (or a preview) betas too, and a stable release once it is the newest. A
release without the app's manifest is not offered.

When the owner updates, the app's core ([update.rs](../../app/src-tauri/src/update.rs)) waits until nothing runs,
then:

1. reads the release's manifest (only from overpressure's own releases);
2. downloads this system's update file with its progress;
3. checks its signature against the key the app was built with
   ([the app's release](../develop/releasing.md#the-app));
4. ends the engine and installs it (on Windows the installer runs without questions);
5. restarts.

The owner's data stays in the data root. A checkout is told of the release and opens its page; a build without the
update key says that it cannot update itself. An app installed from a .deb or .rpm is offered no update: its core
tells the engine which package it came from (`OVERPRESSURE_APP_PACKAGE`, from the kind of bundle Tauri marks in the
binary), and apt or dnf updates it from [packages.overpressure.org](https://packages.overpressure.org), which takes
each release's packages. What the owner sees: [updating overpressure](../use/app.md#updating-overpressure).
