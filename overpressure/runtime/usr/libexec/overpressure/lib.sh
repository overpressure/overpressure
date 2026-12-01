# SPDX-License-Identifier: Unlicense
# shellcheck shell=dash
# Shared helpers of overpressure's headset runtime (sourced, busybox ash): the recovery's
# scripts and the installed system's (its preinit). The headset's values are in /etc/overpressure/headset.

# The settings are for the scripts that source this file (SC2034: unused here).
# shellcheck disable=SC2034
OP_RUN=/run/overpressure
OP_LOG=$OP_RUN/boot.log
OP_LIB=/usr/libexec/overpressure

# The headset's values (its etc/overpressure/headset): its name and stock system, its USB link's
# addresses and strings, its reboot and probe programs, its data partition's label; defaults where it has
# none. The kernel words overpressure.ip and overpressure.host_ip override the addresses (usb-gadget).
OP_NAME=headset
OP_STOCK="the stock system"
OP_IP=172.16.42.1
OP_HOST_IP=172.16.42.2
OP_PREFIX=24
OP_USB_MANUFACTURER=overpressure
OP_USB_PRODUCT="overpressure Linux"
OP_REBOOT=reboot
OP_PROBE=overpressure-probe
# The headset's screen program for the recovery menu (overpressure-init's recovery-ui): none, no menu.
OP_UI=
# The installed system's data partition: its name, its file system label, the marker of its first boot (preinit).
OP_DATA_PART=userdata
OP_DATA_LABEL=overpressure-data
OP_DATA_MARKER=.overpressure-initialized
# shellcheck source=/dev/null
[ ! -r /etc/overpressure/headset ] || . /etc/overpressure/headset

uptime_s() {
	read -r up _ < /proc/uptime 2>/dev/null
	echo "${up:-?}"
}

# log MESSAGE: kernel log (-> pstore console-ramoops), boot.log and pmsg.
# pmsg-ramoops survives a warm reboot, so after rebooting into the stock system the
# last messages can be read from /sys/fs/pstore/pmsg-ramoops-0 (root).
log() {
	echo "overpressure: $*" > /dev/kmsg 2>/dev/null
	[ -d "$OP_RUN" ] && echo "[$(uptime_s)] $*" >> "$OP_LOG"
	[ -c /dev/pmsg0 ] && echo "overpressure[$(uptime_s)]: $*" > /dev/pmsg0 2>/dev/null
	return 0
}

# web_token: the status page's token for this start, made on first use. A POST that changes something carries it
# (web_allowed): a page on another site cannot read it, so it cannot restart the headset through the page's scripts.
web_token() {
	[ -s "$OP_RUN/web.token" ] || head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$OP_RUN/web.token"
	cat "$OP_RUN/web.token"
}

# web_allowed BODY: whether a POST's form BODY carries this start's token (token=..., last).
web_allowed() {
	case "$1" in
	*token=*) [ "${1##*token=}" = "$(web_token)" ] ;;
	*) return 1 ;;
	esac
}

# boot_arg NAME DEFAULT: value of overpressure.NAME=... from /proc/cmdline.
boot_arg() {
	local word key="overpressure.$1="
	for word in $(cat /proc/cmdline 2>/dev/null); do
		case "$word" in
		"$key"*) echo "${word#"$key"}"; return 0 ;;
		"overpressure.$1") echo 1; return 0 ;;
		esac
	done
	echo "$2"
}

# stage1_arg NAME DEFAULT: boot_arg's name before interface 2. overpressure/packages' overpressure-base up to
# 2026.11.25 calls it in the installed system's preinit (the CPU governor, the failover) and fail-to-fastboot.
stage1_arg() {
	boot_arg "$@"
}

# cmdline_arg NAME: value of NAME=... (e.g. androidboot.serialno) or empty.
cmdline_arg() {
	local word
	for word in $(cat /proc/cmdline 2>/dev/null); do
		case "$word" in "$1="*) echo "${word#"$1="}"; return 0 ;; esac
	done
}

device_serial() {
	local s
	s=$(cmdline_arg androidboot.serialno)
	[ -n "$s" ] || s=$(cat /sys/devices/soc0/serial_number 2>/dev/null)
	[ -n "$s" ] || s=overpressure
	echo "$s"
}

# write VALUE FILE: echo into sysfs/configfs, log on failure.
write() {
	if ! echo "$1" > "$2" 2>/dev/null; then
		log "write '$1' > $2 failed"
		return 1
	fi
}

# led STATE: drive the headset's RGB status LED if the kernel exposes it.
#   boot = blue, ready = green, waiting = amber, error = blinking red, off.
# Only LEDs named after a plain colour are touched; flash, torch, IR and
# backlight LEDs are never changed.
led() {
	[ "$(boot_arg led 1)" = 1 ] || return 0
	local r=0 g=0 b=0 blink=0 d name v max
	case "$1" in
	boot) b=1 ;;
	ready) g=1 ;;
	waiting) r=1; g=1 ;;
	error) r=1; blink=1 ;;
	esac
	for d in /sys/class/leds/*; do
		[ -e "$d/brightness" ] || continue
		name=${d##*/}
		case "$name" in
		*flash* | *torch* | *ir* | *wled* | *backlight* | *lcd* | *kpd* | *button* | *vib* | *switch*) continue ;;
		red | *:red | *_red | red_*) v=$r ;;
		green | *:green | *_green | green_*) v=$g ;;
		blue | *:blue | *_blue | blue_*) v=$b ;;
		*) continue ;;
		esac
		max=$(cat "$d/max_brightness" 2>/dev/null)
		[ -n "$max" ] && [ "$max" -gt 0 ] 2>/dev/null || max=255
		echo none > "$d/trigger" 2>/dev/null
		if [ "$v" = 1 ]; then
			echo $(( max > 16 ? max / 4 : max )) > "$d/brightness" 2>/dev/null
			[ "$blink" = 1 ] && echo timer > "$d/trigger" 2>/dev/null
		else
			echo 0 > "$d/brightness" 2>/dev/null
		fi
	done
	return 0
}

# Wait until FILE exists (poll), at most SECONDS (0 = forever).
wait_for() {
	local i=0
	while [ ! -e "$1" ]; do
		[ "${2:-0}" -gt 0 ] && [ "$i" -ge "$2" ] && return 1
		sleep 1
		i=$((i + 1))
	done
}

# ext_label DEVICE: the volume name of an ext2/3/4 file system, from its superblock (this
# image has no e2label); fails without one. Magic 0xEF53 at 1080, the name at 1144 (16 bytes).
ext_label() {
	[ "$(dd if="$1" bs=1 skip=1080 count=2 2>/dev/null | od -An -tx1 | tr -d ' \n')" = 53ef ] || return 1
	dd if="$1" bs=1 skip=1144 count=16 2>/dev/null | tr -d '\000'
}
