# SPDX-License-Identifier: Unlicense
# shellcheck shell=dash
# Every login shell of overpressure's recovery (ssh, telnet, serial): someone reached the shell, so the USB link
# works and the recovery deadline stops (recovery-watch).
touch /run/overpressure/no-autoreboot 2>/dev/null

# The prompt names the headset (its image's name), the restart words its reboot program takes; the banner once.
. /usr/libexec/overpressure/lib.sh
PS1="\\[\\033[1;32m\\]${OP_IMAGE_PREFIX:-overpressure}\\[\\033[0m\\]:\\w\\$ "
# shellcheck disable=SC2139  # the headset's program, expanded now
alias fastboot-mode="$OP_REBOOT bootloader"
# shellcheck disable=SC2139  # the headset's program, expanded now
alias android="$OP_REBOOT"
if [ -z "$OP_BANNER_SHOWN" ] && [ -t 1 ]; then
	export OP_BANNER_SHOWN=1
	overpressure-info
fi
