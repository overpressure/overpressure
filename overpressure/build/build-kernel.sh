#!/usr/bin/env bash
# SPDX-License-Identifier: Unlicense
# A headset's kernel from a checkout of overpressure/linux, by the values in its kernel.json (since 1.16): Image.gz,
# its device tree, config, version and build.json. overpressure/linux's CI and the kernel step (build-kernel-step.sh)
# run it; a headset made before 1.16 has its own kernel/build-tree.sh, which sources build-kernel-tree.sh itself.
#
#   overpressure/build/build-kernel.sh HEADSET TREE WORKDIR OUTDIR
#
# HEADSET  the headset's folder: its kernel.json names the release it pins (repository, tag, commit, image, files)
#          and, under "build", its device tree (qcom/DTB.dtb), the config fragment merged over Valve's
#          gabe_defconfig (arch/arm64/configs/FRAGMENT in TREE) and the host name uname -v carries.
# TREE     a clean checkout of overpressure/linux at one of the headset's commits.
# WORKDIR  the build's output tree (O=) and state (Linux file system; a few GB).
# OUTDIR   Image.gz, DTB.dtb, config, version and build.json.
#
# build-kernel-tree.sh does the build: reproducibly, in the build container, incrementally, through ccache with
# CCACHE_DIR.
# shellcheck disable=SC2034  # DTB, FRAGMENT, KERNEL_HOST, KERNEL_RECORD, tree, work, out: build-kernel-tree.sh's
set -euo pipefail

[ $# -eq 4 ] || { sed -n '7,14p' "$0" >&2; exit 2; }
headset=$(cd "$1" && pwd)
[ -f "$headset/kernel.json" ] || { echo "$headset has no kernel.json" >&2; exit 2; }
read -r DTB FRAGMENT KERNEL_HOST < <(python3 -c '
import json, sys
build = json.load(open(sys.argv[1])).get("build") or sys.exit("kernel.json names no build (dtb, fragment, host)")
print(build["dtb"], build["fragment"], build["host"])' "$headset/kernel.json")
KERNEL_RECORD=""
tree=$(realpath "$2")
mkdir -p "$3" "$4"
work=$(realpath "$3") out=$(realpath "$4")
# shellcheck source=build-kernel-tree.sh
source "$(dirname "$0")/build-kernel-tree.sh"
