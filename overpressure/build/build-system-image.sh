#!/bin/bash
# SPDX-License-Identifier: Unlicense
# A headset's read-only system on its super partition, made straight from the image root build-userspace.sh leaves:
# no image file, no archive. As root in the headset's build host, from overpressure's recovery, whose installer
# (overpressure-install build) makes the partition writable for it and read-only again:
#
#   overpressure/build/build-system-image.sh HEADSET BUILD_ROOT DEVICE
#
# ext4 with a journal (steamos-readonly disable makes it writable until the next upgrade) and without the features
# an older stock kernel cannot mount, made with mke2fs -d from a read-only overlay of the image root's layers
# (BUILD_ROOT/overlay/upper over BUILD_ROOT/packages/environment/base, build-userspace.sh's): only what the system
# holds is written. /data is the data partition's mount point. HEADSET/userspace/build.sh gives PREFIX (the label
# PREFIX-system) and SUPER_MIB, the size of its super partition. The same build gives the same bytes: the build's
# identity (the image's /usr/share/PREFIX/userspace-build.sha256) gives the UUID and the directory hash seed,
# SOURCE_DATE_EPOCH every time the file system records. It prints the file system's size and the build's identity:
#
#   system BYTES BUILD_ID
set -euo pipefail

source_dir=$(cd "${1:?specify the headset folder}" && pwd)
root=${2:?specify the build root}
device=${3:?specify the partition}
: "${SOURCE_DATE_EPOCH:?the commit time of the tree}"
PREFIX="" SUPER_MIB=""
# shellcheck source=/dev/null
source "$source_dir/userspace/build.sh"
[[ -n $PREFIX && -n $SUPER_MIB ]] || { echo "$source_dir/userspace/build.sh names no PREFIX or SUPER_MIB" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ -b "$device" ] || { echo "$device is no block device" >&2; exit 1; }
base=$root/packages/environment/base upper=$root/overlay/upper
[ -d "$base" ] && [ -d "$upper" ] || { echo "no image root in $root: build the userspace first" >&2; exit 1; }

work=$(mktemp -d "/var/tmp/$PREFIX-system.XXXXXX")
tree=$work/tree
mkdir -p "$tree"
# Both layers below, none above: the overlay is read-only, and the upper layer's whiteouts hide what it removed.
mount -t overlay overlay -o "ro,lowerdir=$upper:$base" "$tree"
trap 'umount "$tree" 2>/dev/null || umount -l "$tree"; rm -rf "$work"' EXIT
[ -x "$tree/usr/lib/systemd/systemd" ] || { echo "the image root has no systemd" >&2; exit 1; }
id=$(cat "$tree/usr/share/$PREFIX/userspace-build.sha256" 2>/dev/null || true)
[[ $id =~ ^[0-9a-f]{64}$ ]] || { echo "the image root names no build (usr/share/$PREFIX/userspace-build.sha256)" >&2; exit 1; }
epoch=$SOURCE_DATE_EPOCH
uuid() { sed -E 's/^(.{8})(.{4})(.{4})(.{4})(.{12}).*/\1-\2-\3-\4-\5/' <<< "$1"; }
# The content plus a margin and the journal, rounded to MiB: free space on a read-only file system is unused,
# and steamos-readonly disable grows it to the whole partition.
JOURNAL_MIB=64
used_mib=$(( $(du -sk "$tree" | cut -f1) / 1024 ))
size_mib=$(( used_mib * 110 / 100 + 128 + JOURNAL_MIB ))
[ "$size_mib" -le "$SUPER_MIB" ] || { echo "the system ($size_mib MiB) does not fit super" >&2; exit 1; }
[ $(( size_mib << 20 )) -le "$(blockdev --getsize64 "$device")" ] || { echo "the system does not fit $device" >&2; exit 1; }
if find "$tree" -mindepth 1 -name '*"*' -print -quit | grep -q .; then
	echo "a path in the image root holds a double quote, which debugfs cannot name" >&2
	exit 1
fi
E2FSPROGS_FAKE_TIME=$epoch mkfs.ext4 -q -F -L "$PREFIX-system" -m 0 -O ^orphan_file,^metadata_csum_seed \
	-J size=$JOURNAL_MIB -U "$(uuid "$id")" -E lazy_itable_init=0,lazy_journal_init=0,root_owner=0:0,hash_seed="$(uuid "${id:32}")" \
	-d "$tree" "$device" "${size_mib}M"
# mke2fs takes each file's times from the tree: every change and access time becomes the build's, and a
# modification time after it (a file the build itself wrote) is clamped to it.
printf 'sif / mtime @%s\nsif / ctime @%s\nsif / atime @%s\n' "$epoch" "$epoch" "$epoch" > "$work/times"
find "$tree" -mindepth 1 -printf '%P\n' |
	awk -v t="@$epoch" '{ printf "sif \"/%s\" ctime %s\nsif \"/%s\" atime %s\n", $0, t, $0, t }' >> "$work/times"
find "$tree" -mindepth 1 -newermt "@$epoch" -printf '%P\n' |
	awk -v t="@$epoch" '{ printf "sif \"/%s\" mtime %s\n", $0, t }' >> "$work/times"
errors=$(E2FSPROGS_FAKE_TIME=$epoch debugfs -w -f "$work/times" "$device" 2>&1 >/dev/null | grep -v '^debugfs [0-9]' || true)
[ -z "$errors" ] || { echo "debugfs: $errors" | head -n 5 >&2; exit 1; }
sync
e2fsck -fn "$device" > /dev/null
echo "system $(( size_mib << 20 )) $id"
