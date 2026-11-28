; SPDX-License-Identifier: Unlicense
; The installer's own steps on Windows (tauri.conf.json: bundle > windows > nsis > installerHooks).
; overpressure's command line is the console twin in engine\bin\ (app/src-tauri/cli): the install puts that folder
; on the user's PATH, once, so that `overpressure doctor` works in every new terminal; the uninstall takes it off
; again. The user's own PATH is changed, never the system's, and only that one entry. An update installs again:
; the entry is there already and stays as it is.

!macro OVERPRESSURE_PATH ACTION
  nsExec::Exec `powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$$dir = '$INSTDIR\engine\bin'; $$path = [Environment]::GetEnvironmentVariable('Path', 'User'); $$entries = @(($$path -split ';') | Where-Object { $$_ -and $$_ -ne $$dir }); if ('${ACTION}' -eq 'add') { $$entries += $$dir }; [Environment]::SetEnvironmentVariable('Path', ($$entries -join ';'), 'User')"`
!macroend

!macro NSIS_HOOK_POSTINSTALL
  !insertmacro OVERPRESSURE_PATH add
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro OVERPRESSURE_PATH remove
!macroend
