// SPDX-License-Identifier: Unlicense
// No console window on Windows in a release build.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

// With arguments it is overpressure's command line in the terminal it was started from (cli.rs), else the app.
fn main() {
    if let Some(code) = overpressure_app_lib::cli::from_the_app() {
        std::process::exit(code);
    }
    overpressure_app_lib::run();
}
