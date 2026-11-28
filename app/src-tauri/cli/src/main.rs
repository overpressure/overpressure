// SPDX-License-Identifier: Unlicense
//! overpressure's command line on Windows: a console program, so that a terminal waits for it and shows what it
//! writes, which the windowed app cannot do. The installer puts it in engine\bin\ and that folder on the user's
//! PATH (app/src-tauri/windows/hooks.nsh): `overpressure doctor` in any new terminal. It runs the engine beside it
//! as the app does (cli.rs), and is nothing else.

#[path = "../../src/cli.rs"]
#[allow(dead_code)] // the app's own entry point (from_the_app) is not the twin's
mod cli;

fn main() {
    let args = cli::arguments(std::env::args_os());
    let exe = std::env::current_exe().unwrap_or_default();
    std::process::exit(cli::run(&exe, &args));
}
