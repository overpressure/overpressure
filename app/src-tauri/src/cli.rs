// SPDX-License-Identifier: Unlicense
//! overpressure's command line through the app's executable: `overpressure doctor` runs
//! `python -m overpressure doctor` with the Python the app carries, in this terminal, and ends with its exit
//! status. The engine is found from where the executable is (`beside`): the app's own resources on every system,
//! and on Windows also from the console twin in `engine\bin\` (app/src-tauri/cli), which the installer puts on
//! the user's PATH, since a windowed program cannot hold a terminal. It uses the standard library only, so that the
//! twin builds without the app's crates.

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::Command;

/// The bundled engine in DIR (scripts/bundle-app.py): its own Python and overpressure's root.
pub fn engine_in(dir: &Path) -> Option<(PathBuf, PathBuf)> {
    let python = if cfg!(windows) {
        dir.join("python").join("python.exe")
    } else {
        dir.join("python").join("bin").join("python3")
    };
    let root = dir.join("root");
    (python.is_file() && root.join("overpressure").is_dir()).then_some((python, root))
}

/// The bundled engine of the installed app whose executable is EXE: in the install folder on Windows (or one up,
/// from the twin in engine\bin\), in Contents/Resources on macOS, in usr/lib/<name> on Linux (the deb's and the
/// AppImage's layout).
pub fn beside(exe: &Path) -> Option<(PathBuf, PathBuf)> {
    let dir = exe.parent()?;
    [
        dir.join("engine"),
        dir.join(".."),
        dir.join("..").join("Resources").join("engine"),
        dir.join("..")
            .join("lib")
            .join("overpressure")
            .join("engine"),
        dir.join("..")
            .join("lib")
            .join("overpressure-app")
            .join("engine"),
    ]
    .iter()
    .find_map(|candidate| engine_in(candidate))
}

/// The arguments of a command-line run: the program's own, without what a system adds when it opens the app
/// (macOS's -psn_ process serial number). Empty: the app opens its window.
pub fn arguments(args: impl Iterator<Item = OsString>) -> Vec<OsString> {
    args.skip(1)
        .filter(|arg| !arg.to_string_lossy().starts_with("-psn_"))
        .collect()
}

/// The command line `python -m overpressure ARGS` with PYTHON in ROOT. The bundled Python sees nothing of the
/// computer's own Python: no user site-packages, no PYTHONPATH or PYTHONHOME.
pub fn command(python: &Path, root: &Path, args: &[OsString]) -> Command {
    let mut command = Command::new(python);
    command
        .arg("-m")
        .arg("overpressure")
        .args(args)
        .current_dir(root)
        .env("PYTHONNOUSERSITE", "1")
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME");
    command
}

#[cfg(windows)]
mod console {
    #[link(name = "kernel32")]
    extern "system" {
        fn AttachConsole(process: u32) -> i32;
        fn SetConsoleCtrlHandler(handler: usize, add: i32) -> i32;
    }

    /// Write to the terminal the windowed app was started from, if any (the twin has its own console).
    pub fn attach() {
        const PARENT: u32 = u32::MAX; // ATTACH_PARENT_PROCESS
        unsafe { AttachConsole(PARENT) };
    }

    /// Let Ctrl-C reach the engine alone: it stops at its next safe point, and this process waits for it.
    pub fn ignore_ctrl_c() {
        unsafe { SetConsoleCtrlHandler(0, 1) };
    }
}

/// Run ARGS as overpressure's command line with the engine beside EXE; return the exit status.
pub fn run(exe: &Path, args: &[OsString]) -> i32 {
    let Some((python, root)) = beside(exe) else {
        eprintln!(
            "error: no overpressure engine beside {} (a development build has none: python -m overpressure in \
             the checkout)",
            exe.display()
        );
        return 2;
    };
    let mut command = command(&python, &root, args);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        let error = command.exec(); // the engine takes this process's place, signals and all
        eprintln!("error: {}: {error}", python.display());
        2
    }
    #[cfg(windows)]
    {
        console::ignore_ctrl_c();
        match command.status() {
            Ok(status) => status.code().unwrap_or(1),
            Err(error) => {
                eprintln!("error: {}: {error}", python.display());
                2
            }
        }
    }
}

/// The windowed app's own command line: with arguments it runs them in the terminal it was started from and
/// returns their exit status; without, None, and the app opens.
pub fn from_the_app() -> Option<i32> {
    let args = arguments(std::env::args_os());
    if args.is_empty() {
        return None;
    }
    #[cfg(windows)]
    console::attach();
    let exe = std::env::current_exe().unwrap_or_default();
    Some(run(&exe, &args))
}

#[cfg(test)]
mod tests {
    use super::{arguments, beside, command};
    use std::ffi::{OsStr, OsString};
    use std::fs;
    use std::path::Path;

    fn engine(dir: &Path) {
        let python = if cfg!(windows) {
            dir.join("python").join("python.exe")
        } else {
            dir.join("python").join("bin").join("python3")
        };
        fs::create_dir_all(python.parent().unwrap()).unwrap();
        fs::write(&python, b"").unwrap();
        fs::create_dir_all(dir.join("root").join("overpressure")).unwrap();
    }

    #[test]
    fn the_engine_is_found_from_the_app_and_from_the_twin() {
        let base = std::env::temp_dir().join(format!("overpressure-cli-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        engine(&base.join("engine"));
        // The twin's own folder, as installed: Linux and macOS resolve bin/.. only through it.
        fs::create_dir_all(base.join("engine").join("bin")).unwrap();
        let (_, root) = beside(&base.join("overpressure.exe")).expect("beside the app");
        assert!(root.ends_with("root"));
        let (_, root) = beside(&base.join("engine").join("bin").join("overpressure.exe"))
            .expect("from the twin");
        assert!(root.ends_with("root"));
        assert!(beside(&base.join("elsewhere").join("x").join("y")).is_none());
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn the_arguments_leave_out_the_program_and_macos_serial() {
        let args = ["app", "-psn_0_123", "doctor"].map(OsString::from);
        assert_eq!(arguments(args.into_iter()), vec![OsString::from("doctor")]);
        assert!(arguments([OsString::from("app")].into_iter()).is_empty());
    }

    #[test]
    fn the_command_is_python_dash_m_overpressure() {
        let command = command(
            Path::new("py"),
            Path::new("root"),
            &[OsString::from("doctor")],
        );
        let args: Vec<_> = command.get_args().collect();
        assert_eq!(args, ["-m", "overpressure", "doctor"]);
        // Nothing of the computer's own Python: no user site-packages, PYTHONPATH and PYTHONHOME removed.
        let mut envs: Vec<_> = command.get_envs().collect();
        envs.sort();
        assert_eq!(
            envs,
            [
                (OsStr::new("PYTHONHOME"), None),
                (OsStr::new("PYTHONNOUSERSITE"), Some(OsStr::new("1"))),
                (OsStr::new("PYTHONPATH"), None),
            ]
        );
    }
}
