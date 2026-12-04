#!/bin/sh
# SPDX-License-Identifier: Unlicense
# The recovery menu's decisions (recovery-menu.sh), the factory reset's selective wipe (data-reset.sh) and the menu's
# idle rule (recovery-policy.sh), without a headset.
set -eu
cd "$(dirname "$0")/.."
. overpressure/runtime/usr/libexec/overpressure/recovery-menu.sh
. overpressure/runtime/usr/libexec/overpressure/data-reset.sh
. overpressure/runtime/usr/libexec/overpressure/recovery-policy.sh
checks=0
check() { checks=$((checks + 1)); }
# refused CMD...: CMD fails (a plain `! CMD` cannot fail the script under set -e).
refused() {
	if "$@"; then
		echo "FAIL: $*" >&2
		exit 1
	fi
}

# The menu's items; Apply update only with a staged update.
[ "$(menu_items menu 0 | cut -d'|' -f1 | tr '\n' ' ')" = "reboot bootloader apply wipe poweroff " ]; check
[ "$(menu_items menu 0 | grep '^apply|')" = "apply|off|Apply update" ]; check
[ "$(menu_items menu 1 | grep '^apply|')" = "apply|item|Apply update" ]; check
# Each screen starts on its first item; the wipe's confirmation on No.
[ "$(menu_first menu 0)" = reboot ]; check
[ "$(menu_first confirm-wipe 0)" = no ]; check
[ -z "$(menu_first connected 0)" ]; check
# The keys move past what cannot be selected, and from one end on to the other.
[ "$(menu_move menu 0 reboot down)" = bootloader ]; check
[ "$(menu_move menu 0 bootloader down)" = wipe ]; check
[ "$(menu_move menu 1 bootloader down)" = apply ]; check
[ "$(menu_move menu 0 wipe up)" = bootloader ]; check
[ "$(menu_move menu 0 reboot up)" = poweroff ]; check
[ "$(menu_move menu 0 poweroff down)" = reboot ]; check
[ "$(menu_move confirm-wipe 0 no down)" = yes ]; check
[ "$(menu_move confirm-wipe 0 yes down)" = no ]; check
[ "$(menu_move pc-done 0 menu down)" = menu ]; check
# What a press of power does.
[ "$(menu_action menu reboot)" = reboot ]; check
[ "$(menu_action menu bootloader)" = bootloader ]; check
[ "$(menu_action menu poweroff)" = poweroff ]; check
[ "$(menu_action menu apply)" = apply ]; check
[ "$(menu_action menu wipe)" = "go confirm-wipe" ]; check
[ "$(menu_action confirm-wipe no)" = "go menu" ]; check
[ "$(menu_action confirm-wipe yes)" = wipe ]; check
[ "$(menu_action failed menu)" = "go menu" ]; check
[ "$(menu_action failed-retry retry)" = retry ]; check
[ "$(menu_action done-wipe reboot)" = reboot ]; check
[ "$(menu_action pc-done menu)" = "go menu" ]; check
# An item of another screen does nothing.
[ "$(menu_action confirm-wipe reboot)" = none ]; check
# An install's progress: the build's steps, then the install's own per cent; nothing before either.
[ -z "$(printf 'building\n' | menu_progress)" ]; check
[ "$(printf 'progress 2\n>> step\nprogress 4/8: the packages\n' | menu_progress)" = 47 ]; check
[ "$(printf 'progress 8/8: done\nprogress 96\n' | menu_progress)" = 96 ]; check
[ "$(printf 'progress part 3: writing\nprogress 3/8\n' | menu_progress)" = 36 ]; check
# Leaving the recovery clears a bootloader message in misc, which would start it again.
menu_clears boot-recovery; check
refused menu_clears normal; check
refused menu_clears ""; check
# Every screen that waits for nothing has a way back to the menu or out.
for state in confirm-wipe failed failed-retry 'done' pc-done done-wipe; do
	menu_items "$state" 0 | grep -Eq '^(menu|no)\|item\|'; check
done
# The screen description the headset's program draws.
screen=$(menu_screen menu reboot 0 "PICO 4" "PICO OS")
[ "$(echo "$screen" | head -n 2 | tr '\n' '|')" = "title overpressure recovery|text PICO 4|" ]; check
echo "$screen" | grep -qx "item reboot Reboot system"; check
echo "$screen" | grep -qx "selected reboot"; check
echo "$screen" | grep -qx "hint Volume to move, power to select"; check
# The wipe's confirmation warns, and its Erase data is the dangerous item.
screen=$(menu_screen confirm-wipe no 0 "PICO 4" "PICO OS")
echo "$screen" | grep -qx "text The system and PICO OS's files stay."; check
echo "$screen" | grep -qx warning; check
echo "$screen" | grep -qx "danger yes"; check
menu_screen wiping "" 0 "PICO 4" "PICO OS" | grep -qx warning; check
menu_screen connected "" 0 "PICO 4" "PICO OS" | grep -qx spinner; check
[ -z "$(menu_screen connected "" 0 "PICO 4" "PICO OS" | grep -E '^(selected|hint)')" ]; check
menu_screen failed menu 0 "PICO 4" "PICO OS" "no partition userdata" | grep -qx "text no partition userdata"; check
menu_screen installing "" 0 "PICO 4" "PICO OS" "" 40 | grep -qx "progress 40"; check
# Its rough length as a label below the bar, and "switched on": nobody has to wear the headset meanwhile.
menu_screen installing "" 0 "PICO 4" "PICO OS" "" 40 | grep -qx "hint This may take up to 10 minutes."; check
for state in installing wiping; do
	menu_screen "$state" "" 0 "PICO 4" "PICO OS" | grep -qx "text Keep the headset switched on."; check
done

# The idle rule: on battery after the idle time since the last key, never on the cable, never with 0.
[ -z "$(menu_reason 599 0 1 600)" ]; check
[ -n "$(menu_reason 600 0 1 600)" ]; check
[ -z "$(menu_reason 900 400 1 600)" ]; check
[ -z "$(menu_reason 9000 0 0 600)" ]; check
[ -z "$(menu_reason 9000 0 1 0)" ]; check

# The factory reset on a data partition's tree: the owner's data goes, the keep-list stays, the next start is a first.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
root=$tmp/data
mkdir -p "$root/var/lib/pico4-stock/vendor" "$root/var/log" "$root/home/steamos/.steam" "$root/root/.ssh" \
	"$root/etc/upper/overpressure" "$root/etc/upper/NetworkManager" "$root/etc/work" "$root/var/tmp/pico4-build"
echo stock > "$root/var/lib/pico4-stock/vendor/file"
echo game > "$root/home/steamos/.steam/game"
echo key > "$root/root/.ssh/authorized_keys"
echo other > "$root/root/.ssh/known_hosts"
echo id > "$root/etc/upper/overpressure/install-id"
echo wifi > "$root/etc/upper/NetworkManager/wifi"
echo log > "$root/var/log/journal"
touch "$root/.pico4-initialized" "$root/lost+found-marker"
kept=$(data_reset "$root" "var/lib/pico4-stock root/.ssh/authorized_keys etc/upper/overpressure/install-id" \
	"home var etc/upper root" .pico4-initialized)
[ "$(echo "$kept" | wc -l)" = 3 ]; check
[ "$(cat "$root/var/lib/pico4-stock/vendor/file")" = stock ]; check
[ "$(cat "$root/root/.ssh/authorized_keys")" = key ]; check
[ "$(cat "$root/etc/upper/overpressure/install-id")" = id ]; check
[ ! -e "$root/home" ]; check
[ ! -e "$root/root/.ssh/known_hosts" ]; check
[ ! -e "$root/etc/upper/NetworkManager" ]; check
[ ! -e "$root/var/log" ]; check
[ ! -e "$root/var/tmp" ]; check
[ ! -e "$root/.pico4-initialized" ]; check
[ -e "$root/lost+found-marker" ]; check
[ -d "$root/etc/work" ]; check
[ ! -e "$root/.overpressure-reset" ]; check
# A keep-list path that is not there is skipped.
kept=$(data_reset "$root" "var/lib/nothing root/.ssh/authorized_keys" "home" .pico4-initialized)
[ "$kept" = "kept root/.ssh/authorized_keys" ]; check
# No data partition: nothing happens.
refused data_reset "$tmp/none" "root" "home" .marker; check
echo "Recovery menu: $checks checks passed"
