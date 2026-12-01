#!/bin/bash
# SPDX-License-Identifier: Unlicense
# A headset's upgrade check: would its image still build on Valve's newest packages? It needs none of the stock
# system's files, so it runs anywhere the build container does (weekly in a headset's CI):
#
#   python -m overpressure container run -- bash overpressure/build/upgrade-check.sh HEADSET WORKDIR OUTPUT_DIR
#
# 1. The userspace build with the newest package databases and a new lock (build-userspace.sh
#    --refresh --update-lock) in WORKDIR/userspace: our packages build against Valve's newest, our
#    patches apply, nothing is left unresolved. What moved since the pinned packages.lock goes into the
#    summary.
# Valve's kernel is followed in overpressure/linux: Valve's new commits move up its layers by pull
# request, where its CI builds them.
#
# OUTPUT_DIR/upgrade-check.md is the summary. The exit status is 1 when a build failed. That the
# session still runs on the result is checked on the headset, before a release.
set -uo pipefail
[ $# -eq 3 ] || { echo "usage: upgrade-check.sh HEADSET WORKDIR OUTPUT_DIR (WORKDIR on a Linux file system)" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)    # overpressure/build
headset=$(cd "$1" && pwd) || exit 2
codename=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["codename"])' "$headset/headset.json") ||
	exit 2
work=$2
out=$3
mkdir -p "$work" "$out"
summary=$out/upgrade-check.md
failed=0

{
	echo "# Upgrade check"
	echo
	echo "## Userspace"
	echo
} > "$summary"
if bash "$here/build-userspace.sh" "$headset" "$work/userspace" "$out/userspace" --refresh --update-lock > "$out/userspace.log" 2>&1; then
	echo "Builds with the newest packages." >> "$summary"
else
	failed=1
	{
		echo "**The build fails** with the newest packages; the log's end:"
		echo
		echo '```'
		tail -n 30 "$out/userspace.log"
		echo '```'
	} >> "$summary"
fi
echo >> "$summary"
if [ -f "$out/userspace/packages.lock" ]; then
	# The lock of the overpressure/packages commit the build took (the headset's userspace/packages.json): SteamOS's,
	# the flavour the build takes by default (an older commit's headsets/CODENAME).
	lock=$work/userspace/project/packages/headsets/$codename/steamos/packages.lock
	[ -f "$lock" ] || lock=$work/userspace/project/packages/headsets/$codename/packages.lock
	python3 "$here/upstream.py" lock-diff "$lock" "$out/userspace/packages.lock" >> "$summary"
fi

cat "$summary"
exit "$failed"
