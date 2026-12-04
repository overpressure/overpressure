// SPDX-License-Identifier: Unlicense
//! The app's own update (docs/internals/downloads.md#the-apps-updates). The engine picks the release
//! (`app_update`); this core
//! reads the manifest that release carries, downloads this system's installer, checks its signature against the
//! key the app was built with (tauri.conf.json's plugins.updater.pubkey; the version it was signed for must be the
//! one the manifest names) and replaces the app: the engine ends first, the app restarts after.
//! A build without a key, as every development build, cannot update itself; nor can an app installed from a .deb
//! or .rpm, which apt or dnf updates from packages.overpressure.org.

use serde::Serialize;
use tauri::{AppHandle, Emitter, Url};
use tauri_plugin_updater::UpdaterExt;

/// Where a manifest may come from: overpressure's own releases.
const RELEASES: &str = "https://github.com/overpressure/overpressure/releases/download/";

/// How far the download is, for the front end ("update-progress").
#[derive(Clone, Serialize)]
struct Progress {
    done: u64,
    total: Option<u64>,
}

/// Whether this build has the update key: the public half of the key the release workflow signs with.
fn has_key(app: &AppHandle) -> bool {
    let plugins = &app.config().plugins.0;
    plugins
        .get("updater")
        .and_then(|updater| updater.get("pubkey"))
        .and_then(|key| key.as_str())
        .is_some_and(|key| !key.trim().is_empty())
}

/// Nothing, or why this build cannot update itself.
fn key(app: &AppHandle) -> Result<(), String> {
    if !has_key(app) {
        Err("This build of overpressure has no update key, so it cannot update itself: download the new release.".into())
    } else {
        Ok(())
    }
}

/// The package this app was installed from, when a package manager updates it: "deb" or "rpm". The bundler
/// marks each Linux bundle's binary with its kind; an AppImage updates itself.
pub fn package() -> Option<&'static str> {
    match tauri::utils::platform::bundle_type() {
        Some(tauri::utils::config::BundleType::Deb) => Some("deb"),
        Some(tauri::utils::config::BundleType::Rpm) => Some("rpm"),
        _ => None,
    }
}

/// Nothing, or why this app leaves its updates to a package manager.
fn managed() -> Result<(), String> {
    match package() {
        Some(_) => {
            Err("overpressure was installed as a package: your package manager updates it.".into())
        }
        None => Ok(()),
    }
}

/// The manifest's URL, when it is one of overpressure's own releases' files. The parsed URL is checked, as it is
/// fetched: in the raw string a %2e%2e is no `..`, parsed it leaves the releases' path.
fn manifest_url(manifest: &str) -> Result<Url, String> {
    let refused = || format!("not a manifest of overpressure's releases: {manifest}");
    let releases = Url::parse(RELEASES).expect("RELEASES is a URL");
    let url = Url::parse(manifest).map_err(|_| refused())?;
    if url.scheme() != releases.scheme()
        || url.host_str() != releases.host_str()
        || url.port() != releases.port()
        || !url.path().starts_with(releases.path())
        || url.path().contains("..")
    {
        return Err(refused());
    }
    Ok(url)
}

/// Download the release @p manifest names, version @p version (semver, as the engine named it), check its
/// signature and install it; `stop_engine` runs before the install. The app restarts with the new version.
pub async fn install(
    app: AppHandle,
    manifest: String,
    version: String,
    stop_engine: impl FnOnce(),
) -> Result<(), String> {
    key(&app)?;
    managed()?;
    let url = manifest_url(&manifest)?;
    let wanted = version.clone();
    let updater = app
        .updater_builder()
        .endpoints(vec![url])
        .map_err(|e| e.to_string())?
        // The engine chose the release; install exactly that one (a beta's stable release, too).
        .version_comparator(move |_current, remote| remote.version.to_string() == wanted)
        .build()
        .map_err(|e| e.to_string())?;
    let update = updater
        .check()
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("overpressure {version} has no app for this system"))?;
    let mut done = 0u64;
    let handle = app.clone();
    let bytes = update
        .download(
            move |chunk, total| {
                done += chunk as u64;
                let _ = handle.emit("update-progress", Progress { done, total });
            },
            || {},
        )
        .await
        .map_err(|e| e.to_string())?;
    stop_engine();
    update.install(bytes).map_err(|e| e.to_string())?;
    app.restart()
}

#[cfg(test)]
mod tests {
    use super::manifest_url;

    #[test]
    fn a_manifest_comes_from_overpressures_releases_only() {
        let own = "https://github.com/overpressure/overpressure/releases/download/2026.12.0/overpressure-app.json";
        assert!(manifest_url(own).is_ok());
        assert!(manifest_url("https://example.com/overpressure-app.json").is_err());
        assert!(
            manifest_url("https://github.com/someone/else/releases/download/1/x.json").is_err()
        );
        assert!(manifest_url(
            "https://github.com/overpressure/overpressure/releases/download/../../x/y.json"
        )
        .is_err());
        // %2e%2e is a `..` once parsed: it leaves the releases for another repository's.
        assert!(manifest_url(
            "https://github.com/overpressure/overpressure/releases/download/%2e%2e/%2e%2e/%2e%2e/%2e%2e/someone/else/releases/download/1/x.json"
        )
        .is_err());
        assert!(manifest_url(
            "https://example.com/overpressure/overpressure/releases/download/2026.12.0/overpressure-app.json"
        )
        .is_err());
    }
}
