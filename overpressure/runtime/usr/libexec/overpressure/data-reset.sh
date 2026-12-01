# SPDX-License-Identifier: Unlicense
# shellcheck shell=dash
# The factory reset's selective wipe of a mounted data partition (sourced: overpressure-install's wipe-data, and the
# host tests on a directory). The owner's data goes; what the headset needs to start on its own again stays.

# data_reset ROOT KEEP WIPE MARKER: in the data partition mounted at ROOT, move each path of KEEP (relative to ROOT)
# aside within the same file system, remove each path of WIPE and the first-boot MARKER, and put KEEP back where it
# was. A KEEP path that is not there is skipped. Nothing outside ROOT is touched, and nothing is copied: the moves
# need no space. Prints each kept path; fails on the first step that does.
data_reset() {
	local root=$1 keep=$2 wipe=$3 marker=$4 aside path parent
	[ -d "$root" ] || return 1
	aside=$root/.overpressure-reset
	rm -rf "${aside:?}" && mkdir "$aside" || return 1
	for path in $keep; do
		[ -e "$root/$path" ] || [ -L "$root/$path" ] || continue
		parent=$(dirname "$path")
		mkdir -p "$aside/$parent" && mv "$root/$path" "$aside/$path" || return 1
	done
	for path in $wipe; do
		rm -rf "${root:?}/$path" || return 1
	done
	rm -f "${root:?}/$marker" || return 1
	for path in $keep; do
		[ -e "$aside/$path" ] || [ -L "$aside/$path" ] || continue
		parent=$(dirname "$path")
		mkdir -p "$root/$parent" && mv "$aside/$path" "$root/$path" || return 1
		echo "kept $path"
	done
	# The SSH directory as the installed system's sshd wants it (keys writes it so too).
	[ ! -d "$root/root/.ssh" ] || chmod 700 "$root/root/.ssh"
	rm -rf "${aside:?}"
}
