#!/bin/sh
# SPDX-License-Identifier: Unlicense
# Build a headset's system on the headset itself, from overpressure's recovery. BASE/src holds the build part the PC
# sends (overpressure's package, the headset's folder in devices/); the build scripts run in a build host on the data
# partition: Holo Core aarch64's rootfs (the one the pinned overpressure/packages builds in) with python, made once
# per Holo snapshot. POSIX sh: a recovery has no bash.
#
#   overpressure/build/build-on-headset.sh BASE HEADSET                  the build: the image root and its manifest
#   overpressure/build/build-on-headset.sh BASE HEADSET --system DEVICE  then the system's file system on DEVICE
#   overpressure/build/build-on-headset.sh BASE HEADSET --boot           the installed system's boot image: from the
#       recovery partition, BASE/boot's kernel files (the kernel release's Image.gz and device tree) and the headset's
#       boot.json, to BASE/boot/boot.img (overpressure.kernelimage installed-boot, an update's install)
#
#   BASE/host   the build host            BASE/root   build-userspace.sh's build root, with the image root
#   BASE/cache  the tree's cache/         BASE/out    the build's manifest
#   BASE/downloads  what the PC downloaded for the build that no cache below keeps
#
# The recovery's installer runs both (overpressure-install build): --system once it has made the
# partition writable, which it sets read-only again after. HEADSET is the headset's folder under BASE/src
# (devices/CODENAME); its userspace/build-on-headset-hook.sh (an older headset's scripts/build-on-headset-hook.sh),
# when it has one, defines before_build (run in the build host's namespace before the build, a fan program, say) and
# after_build (its cleanup), and its userspace/build.sh names PREFIX (the system's name: PREFIX-system).
# The PC downloads everything first (overpressure.prefetch) and sends it in BASE/src/prefetch, laid out as BASE:
# each file goes into place, where the build finds it and downloads nothing again. What the PC did not send is
# downloaded here, as without it. BASE/src/flavour, when the PC wrote one, names the system the owner chose
# (build-userspace.sh --flavour).
# Downloads go through ALL_PROXY when it is set (the PC's connection: a SOCKS proxy from ssh -R,
# names resolved there), else over the headset's own network. SOURCE_DATE_EPOCH and
# OVERPRESSURE_COMMIT name the tree, which has no Git.
set -eu
# The build in a mount namespace of its own, nothing propagated: on the installed system / is shared,
# and the lazy unmount of a recursive bind of /sys took the system's own cgroup and configfs mounts
# with it (every unit after it failed, the reboot never happened). Its mounts go with the namespace.
if [ -z "${OVERPRESSURE_BUILD_NAMESPACE:-}" ]; then
	OVERPRESSURE_BUILD_NAMESPACE=1 exec unshare --mount --propagation private sh "$0" "$@"
fi
base=${1:?specify the build folder}
headset=${2:?specify the headset folder}
system="" boot=""
case "${3:-}" in
--system) system=${4:?specify the partition} ;;
--boot) boot=1 ;;
esac
src=$base/src host=$base/host
relative=${headset#"$src"/}   # devices/CODENAME, as the build host sees it under /build/src
: "${SOURCE_DATE_EPOCH:?the commit time of the tree}" "${OVERPRESSURE_COMMIT:?the commit of the tree}"
log() { printf '>> %s\n' "$*"; }
die() { echo "build-on-headset: $*" >&2; exit 1; }
# shellcheck source=fetch.sh
. "$(dirname "$0")/fetch.sh"

# One build at a time: the build roots are shared.
exec 9> "$base/.lock"
flock -n 9 || die "another build runs in $base"

# mnt ARGS...: mount, remembered for the cleanup (innermost first).
mounts="" last=""
mnt() {
	mount "$@"
	eval "last=\${$#}"
	mounts="$last $mounts"
}
# The headset's hooks: before_build and after_build, no-ops without them.
before_build() { :; }
after_build() { :; }
for hook in "$headset/userspace/build-on-headset-hook.sh" "$headset/scripts/build-on-headset-hook.sh"; do
	if [ -f "$hook" ]; then
		# shellcheck source=/dev/null
		. "$hook"
		break
	fi
done
cleanup() {
	after_build
	for m in $mounts; do umount -l "$m" 2>/dev/null || true; done
	mounts=""
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
# unmount_below DIR: what a stopped build left mounted under DIR.
unmount_below() {
	awk -v d="$1/" 'index($2 "/", d) == 1 {print $2}' /proc/mounts | sort -r | while read -r m; do
		umount -l "$m" 2>/dev/null || true
	done
}
api() {
	mkdir -p "$1/proc" "$1/sys" "$1/dev" "$1/run" "$1/tmp"
	mnt -t proc proc "$1/proc"
	mnt -o rbind /sys "$1/sys"
	mnt -o rbind /dev "$1/dev"
	mnt -t tmpfs tmpfs "$1/run"
	mnt -t tmpfs tmpfs "$1/tmp"
}
in_host() {
	chroot "$host" /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/bin LANG=C.UTF-8 HOME=/root \
		SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" OVERPRESSURE_COMMIT="$OVERPRESSURE_COMMIT" \
		${ALL_PROXY:+ALL_PROXY="$ALL_PROXY"} "$@"
}

# host_lock BUILD_HOST_JSON: its lock, "FILE SHA256" per line (one entry per line, as prefetch lock-host writes it).
host_lock() {
	[ -f "$1" ] || return 0
	awk '/^ "lock": [{]/ { k = 1; next } k && /^ [}]/ { exit }
		k { n = $1; v = $2; sub(/^"/, "", n); sub(/":$/, "", n); gsub(/[",]/, "", v); print n, v }' "$1"
}

# The pinned overpressure/packages: the build's, and the headset's hooks' (before_build fetches from it).
field() { sed -n "s/^ *\"$1\": *\"\([^\"]*\)\".*/\1/p" "$headset/userspace/packages.json"; }
repository=$(field repository) commit=$(field commit)
[ -n "$repository" ] && [ ${#commit} = 40 ] || die "no packages pin in $src"

# The system's file system from a finished build, on its partition: the build host and the image root are there.
if [ -n "$system" ]; then
	[ -f "$host/.overpressure-host" ] || die "no build host in $base: build first"
	api "$host"
	before_build
	for d in src root; do
		mkdir -p "$host/build/$d"
		mnt -o bind "$base/$d" "$host/build/$d"
	done
	log "writing the system to $system"
	in_host bash /build/src/overpressure/build/build-system-image.sh "/build/src/$relative" /build/root "$system"
	exit 0
fi

# The installed system's boot image from a finished build's host, which has python: the same code and bytes as a
# computer's (kernelimage installed-boot). The recovery partition is read through /dev, bound into the host.
if [ -n "$boot" ]; then
	[ -f "$host/.overpressure-host" ] || die "no build host in $base: build first"
	dtb=$(sed -n 's/^ *"dtb": *"\([^"]*\)".*/\1/p' "$headset/kernel.json")
	[ -n "$dtb" ] && [ -f "$headset/boot.json" ] || die "no device tree in kernel.json or no boot.json in $headset"
	[ -f "$base/boot/Image.gz" ] && [ -f "$base/boot/$dtb.dtb" ] || die "no Image.gz or $dtb.dtb in $base/boot"
	api "$host"
	for d in src boot; do
		mkdir -p "$host/build/$d"
		mnt -o bind "$base/$d" "$host/build/$d"
	done
	log "making the boot image"
	in_host PYTHONPATH=/build/src python3 -m overpressure.kernelimage installed-boot /dev/block/by-name/recovery \
		/build/boot/Image.gz "/build/boot/$dtb.dtb" "/build/src/$relative/boot.json" /build/boot/boot.img
	exit 0
fi

# The PC's downloads into place (the paths hold no newlines: the PC's manifest).
if [ -d "$src/prefetch" ]; then
	(cd "$src/prefetch" && find . -type f) > "$base/.prefetch"
	count=0
	while IFS= read -r f; do
		mkdir -p "$base/$(dirname "$f")"
		mv -f "$src/prefetch/$f" "$base/$f"
		count=$((count + 1))
	done < "$base/.prefetch"
	rm -rf "$src/prefetch" "$base/.prefetch"
	log "$count files from the PC's downloads"
fi

# The Holo snapshot the pinned overpressure/packages builds in (its build/packages.sh).
if [ -s "$base/downloads/packages-$commit.sh" ]; then
	cp "$base/downloads/packages-$commit.sh" "$base/packages.sh"
else
	fetch "https://raw.githubusercontent.com/$repository/$commit/build/packages.sh" "$base/packages.sh" ||
		die "could not fetch $repository's build/packages.sh at $commit"
fi
setup=$(cat "$base/packages.sh")
pin() { printf '%s\n' "$setup" | sed -n "s/^$1=//p"; }
snapshot=$(pin HOLO_SNAPSHOT) sha=$(pin HOLO_SHA256)
url=$(pin HOLO_URL | sed "s/\$HOLO_SNAPSHOT/$snapshot/")
[ -n "$snapshot" ] && [ ${#sha} = 64 ] && [ -n "$url" ] || die "no Holo pin in $repository's build/packages.sh"

mkdir -p "$base/cache" "$base/root/packages" "$base/out"
unmount_below "$host"
# Where packages.sh looks for the archive: the build environment unpacks the same one.
archive=$base/root/packages/holo-$snapshot.rootfs.zst
if [ "$(cat "$host/.overpressure-host" 2>/dev/null)" != "$sha" ]; then
	if [ "$(sha256sum "$archive" 2>/dev/null | cut -d' ' -f1)" != "$sha" ]; then
		log "downloading Holo Core aarch64 $snapshot"
		fetch "$url" "$archive" || die "could not download Holo Core aarch64 $snapshot"
	fi
	[ "$(sha256sum "$archive" | cut -d' ' -f1)" = "$sha" ] || die "$archive is not the pinned Holo rootfs"
	log "making the build host: Holo Core aarch64 $snapshot with python"
	rm -rf "$host"
	mkdir -p "$host"
	zstd -qdc "$archive" | tar -x --numeric-owner -C "$host"
	# Names resolve where the proxy is; the build environments copy this file.
	rm -f "$host/etc/resolv.conf"
	: > "$host/etc/resolv.conf"
	api "$host"
	# python from the downloads by build-host.json's lock (userspace/build-host.json), each file by its SHA-256:
	# installed from the files themselves (pacman -U), without a database or a download, so offline too (pacman 7
	# downloads a cached package again when its signature file is not cached beside it). A file that differs stops
	# the build. Without a lock, the downloads by the repository's databases, else the repository itself.
	server=$(sed -n 's/^Server *= *//p' "$host/etc/pacman.d/mirrorlist" | head -n 1)
	locked=$(host_lock "$headset/userspace/build-host.json")
	if [ -n "$locked" ] && [ -d "$base/downloads/host/pkg" ]; then
		: > "$host/.overpressure-host-files"
		printf '%s\n' "$locked" | while read -r name sha; do
			[ "$(sha256sum "$base/downloads/host/pkg/$name" 2>/dev/null | cut -d' ' -f1)" = "$sha" ] ||
				die "$name is not the build host's locked package"
			cp "$base/downloads/host/pkg/$name" "$host/var/cache/pacman/pkg/"
			echo "/var/cache/pacman/pkg/$name" >> "$host/.overpressure-host-files"
		done
		log "the build host's python from the locked downloads"
		# shellcheck disable=SC2046  # one path per locked file, no spaces in them
		in_host pacman -U --noconfirm --needed $(cat "$host/.overpressure-host-files") >/dev/null
		rm -f "$host/.overpressure-host-files"
	elif [ -s "$base/downloads/host/server" ] && [ "$(cat "$base/downloads/host/server")" = "$server" ] &&
		[ -s "$base/downloads/host/sync/core.db" ]; then
		cp "$base"/downloads/host/sync/*.db "$host/var/lib/pacman/sync/"
		cp "$base"/downloads/host/pkg/*.pkg.tar.zst "$host/var/cache/pacman/pkg/"
		log "the build host's python from the PC's downloads"
		fetch_pacman in_host pacman -S --noconfirm --needed python >/dev/null
	else
		fetch_pacman in_host pacman -Sy --noconfirm --needed python >/dev/null
	fi
	cleanup
	echo "$sha" > "$host/.overpressure-host"
fi

# The tree, its cache, the build root and the output as /build in the build host.
ln -sfn /build/cache "$src/cache"
api "$host"
before_build
for d in src cache root out; do
	mkdir -p "$host/build/$d"
	mnt -o bind "$base/$d" "$host/build/$d"
done
# A checkout of overpressure/packages the PC sent along (dev install --packages DIR): its
# recipes that differ from the pinned commit's are built here, as in the build container.
packages=""
[ ! -f "$src/packages/build/packages.sh" ] || packages="--packages /build/src/packages"
# The image's package databases the PC downloaded, for a new base root.
[ ! -d "$base/root/downloads/databases" ] || packages="$packages --databases /build/root/downloads/databases"
# The system the owner chose (src/flavour, which the PC writes into the tree); without it the build's default.
if [ -s "$src/flavour" ]; then
	flavour=$(cat "$src/flavour")
	case "$flavour" in *[!a-z0-9-]*) die "the tree's flavour may hold lowercase letters, digits and dashes" ;; esac
	packages="$packages --flavour $flavour"
fi
in_host bash -c "bash /build/src/overpressure/build/build-userspace.sh /build/src/$relative /build/root /build/out $packages"
