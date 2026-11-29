#!/system/bin/sh
# SPDX-License-Identifier: Unlicense
# The acceptance runner's preflight (overpressure.acceptance) - runs ON the headset under the maker's Android
# system, as the unprivileged adb shell user. Pushed and started by overpressure hwtest preflight.
#
# It runs the stage-1 root's Alpine programs on the maker's own kernel (through the musl loader, so nothing has
# to be installed) and records the facts a maintenance system relies on. No root, no unlock needed; it only
# touches OP_PREFLIGHT_DIR and removes the unpacked files again. OP_REBOOT names the headset's restart program
# in the stage-1 root; hook.sh in that folder, the headset's own (AcceptanceRunner.PREFLIGHT_HOOK), may define
# headset_checks (more checks, with t and alp below) and headset_facts (more facts, echoed).
# shellcheck shell=sh

D=${OP_PREFLIGHT_DIR:-/data/local/tmp/overpressure}
R=$D/rootfs
LD=$R/lib/ld-musl-aarch64.so.1
pass=0
fail=0

cd "$D" || exit 1
rm -rf "$R" && mkdir -p "$R"
if ! tar -xf "$D/rootfs.tar" -C "$R" 2>"$D/tar.err"; then
	echo "note: tar reported problems (usually harmless): $(head -c 300 "$D/tar.err")"
fi
# Run an Alpine binary with its own libraries.
alp() {
	"$LD" --library-path "$R/lib:$R/usr/lib" "$@"
}
t() {
	name=$1
	shift
	if out=$("$@" 2>&1); then
		echo "ok   $name: $(echo "$out" | head -n 1 | cut -c1-100)"
		pass=$((pass + 1))
	else
		echo "FAIL $name (exit $?): $(echo "$out" | head -n 3 | tr '\n' ' ' | cut -c1-300)"
		fail=$((fail + 1))
	fi
}
headset_checks() { :; }
headset_facts() { :; }
if [ -f "$D/hook.sh" ]; then
	# shellcheck source=/dev/null
	. "$D/hook.sh"
fi

echo "== headset"
for p in ro.build.fingerprint ro.oem.state ro.product.model ro.boot.verifiedbootstate \
	ro.boot.flash.locked ro.boot.vbmeta.device_state sys.usb.controller sys.usb.config; do
	echo "$p=$(getprop "$p")"
done
echo "kernel=$(uname -r) $(uname -m)"
echo
echo "== the Linux userspace on this kernel"
# What the headset runtime runs in every maintenance system: BusyBox, its extras and dropbear.
t "musl loader + busybox" alp "$R/bin/busybox" true
t "busybox sh, arithmetic" alp "$R/bin/busybox" sh -c 'echo $((6*7))'
t "busybox fractional sleep" alp "$R/bin/busybox" sleep 0.2
t "busybox md5sum" alp "$R/bin/busybox" md5sum "$R/bin/busybox"
t "busybox awk" alp "$R/bin/busybox" awk 'BEGIN { print 21 * 2 }'
t "busybox-extras udhcpd" alp "$R/bin/busybox-extras" udhcpd --help
t "busybox-extras telnetd" alp "$R/bin/busybox-extras" telnetd --help
t "busybox-extras httpd" alp "$R/bin/busybox-extras" httpd --help
t "dropbear" alp "$R/usr/sbin/dropbear" -V
rm -f "$D/test_hostkey" "$D/test_hostkey.pub"
t "dropbearkey (getrandom + crypto)" alp "$R/usr/bin/dropbearkey" -t ed25519 -f "$D/test_hostkey"
rm -f "$D/disk.img"
t "dd 8 MiB image" alp "$R/bin/busybox" dd if=/dev/zero of="$D/disk.img" bs=1048576 count=8
if [ -n "${OP_REBOOT:-}" ]; then
	t "$OP_REBOOT (static, --help only)" "$R/usr/sbin/$OP_REBOOT" --help
fi
headset_checks
echo
echo "== facts a maintenance system relies on (some may be hidden from the shell user)"
echo "udc: $(ls /sys/class/udc 2>&1 | tr '\n' ' ')"
echo "leds: $(ls /sys/class/leds 2>&1 | tr '\n' ' ')"
echo "drm: $(ls /sys/class/drm 2>&1 | tr '\n' ' ')"
echo "backlight: $(ls /sys/class/backlight 2>&1 | tr '\n' ' ')"
echo "cpufreq governors: $(cat /sys/devices/system/cpu/cpufreq/policy*/scaling_governor 2>&1 | tr '\n' ' ')"
echo "pstore: $(ls /sys/fs/pstore 2>&1 | tr '\n' ' ')"
if zcat /proc/config.gz >/dev/null 2>&1; then
	echo "kernel config: $(zcat /proc/config.gz | grep -E '^(# )?CONFIG_(DEVTMPFS|USB_CONFIGFS_NCM|RD_GZIP)[ =]' | tr '\n' ' ')"
else
	echo "kernel config: /proc/config.gz not readable as shell"
fi
headset_facts

rm -rf "$R" "$D/disk.img" "$D/test_hostkey" "$D/test_hostkey.pub" "$D/tar.err"
echo
echo "PREFLIGHT: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
