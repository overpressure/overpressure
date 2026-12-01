# SPDX-License-Identifier: Unlicense
# shellcheck shell=dash
# Return a recovery reason, or nothing while the recovery can keep running.
# Arguments: uptime, connect deadline, test deadline, test mode, reachable, acknowledged,
# and the uptime of the host's last contact (0 or empty: none). The test deadline (the
# maximum runtime) counts from Linux start, or from that contact when the host renews it
# (the dev loop does with every command), so it ends abandoned runs, not sessions in use.
recovery_reason() {
	if [ "$4" = 1 ] && [ "$(($1 - ${7:-0}))" -ge "$3" ]; then
		if [ "${7:-0}" -gt 0 ]; then
			echo "maximum runtime: no host contact for ${3}s"
		else
			echo "hardware test exceeded ${3}s"
		fi
	elif [ "$2" -gt 0 ] && [ "$1" -ge "$2" ]; then
		if [ "$4" = 1 ] && [ "$6" != 1 ]; then
			echo "hardware runner did not authenticate within ${2}s"
		elif [ "$4" != 1 ] && [ "$5" != 1 ]; then
			echo "no usable USB connection within ${2}s"
		fi
	fi
}

# Return why an untouched recovery menu powers the headset off, or nothing. Arguments: uptime, the uptime of the
# last key or contact of the PC (0 or empty: none), on battery (1), and the idle time (seconds, 0: never). On the
# cable it waits: the PC may come back, and the battery does not run down.
menu_reason() {
	if [ "$3" = 1 ] && [ "$4" -gt 0 ] && [ "$(($1 - ${2:-0}))" -ge "$4" ]; then
		echo "the menu was untouched on battery for ${4}s"
	fi
}
