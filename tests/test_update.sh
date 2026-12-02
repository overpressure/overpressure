#!/bin/sh
# SPDX-License-Identifier: Unlicense
# A headset's signed update checked in the recovery's shell (update.sh), as overpressure/update.py checks it on a
# computer: a manifest in update.py's canonical layout, signed with a key made here.
set -eu
cd "$(dirname "$0")/.."
. overpressure/runtime/usr/libexec/overpressure/update.sh
checks=0
check() { checks=$((checks + 1)); }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
openssl genpkey -algorithm ed25519 -out "$tmp/key.pem" 2> /dev/null
openssl pkey -in "$tmp/key.pem" -pubout -out "$tmp/key.pub"
openssl genpkey -algorithm ed25519 -out "$tmp/other.pem" 2> /dev/null
openssl pkey -in "$tmp/other.pem" -pubout -out "$tmp/other.pub"

dir=$tmp/update
mkdir "$dir"
printf 'the build tree' | gzip -n > "$dir/tree.tar.gz"
tree=$(sha256sum < "$dir/tree.tar.gz" | cut -d' ' -f1)
size=$(wc -c < "$dir/tree.tar.gz" | tr -d ' ')
image=$(printf 'kernel' | sha256sum | cut -d' ' -f1)
# update.py's dumps: keys sorted, one space of indent, the kernel's files by two.
cat > "$dir/manifest.json" << EOF
{
 "commit": "2026.12.1-0-gabc",
 "epoch": 1796167985,
 "format": 1,
 "headset": "phoenix",
 "kernel": {
  "Image.gz": "$image",
  "sm8250-pico4-phoenix.dtb": "$tree"
 },
 "overpressure": "2026.12.1",
 "overpressure_commit": "$(printf 'b%.0s' $(seq 40))",
 "recovery": "2026.12.0b1",
 "tree": "$tree",
 "tree_bytes": $size,
 "version": "2026.12.1"
}
EOF
sign() { openssl pkeyutl -sign -rawin -inkey "$1" -in "$dir/manifest.json" -out "$dir/manifest.json.sig"; }
sign "$tmp/key.pem"

# The manifest's values, by line.
[ "$(update_value "$dir/manifest.json" headset)" = phoenix ]; check
[ "$(update_value "$dir/manifest.json" tree_bytes)" = "$size" ]; check
[ "$(update_value "$dir/manifest.json" epoch)" = 1796167985 ]; check
[ "$(update_value "$dir/manifest.json" version)" = 2026.12.1 ]; check
[ -z "$(update_value "$dir/manifest.json" Image.gz)" ]; check # a kernel file is no top-level field
[ "$(update_kernel "$dir/manifest.json" | head -n 1)" = "Image.gz $image" ]; check
[ "$(update_kernel "$dir/manifest.json" | wc -l | tr -d ' ')" = 2 ]; check
# A file name keeps its colons (a package's epoch, zlib-1:1.3.1): only the quotes and the separator go.
printf ' "kernel": {
  "zlib-1:1.3.1-2.pkg": "%s"
 },
' "$image" > "$tmp/epoch.json"
[ "$(update_kernel "$tmp/epoch.json")" = "zlib-1:1.3.1-2.pkg $image" ]; check

# A signed update checks, for its headset.
[ "$(update_check "$dir" "$tmp/key.pub" phoenix)" = "update phoenix 2026.12.1" ]; check
[ "$(update_check "$dir" "$tmp/key.pub")" = "update phoenix 2026.12.1" ]; check
# Another headset, another key, no key: refused with the reason.
! update_check "$dir" "$tmp/key.pub" hollywood > "$tmp/out"; check
grep -q "another headset" "$tmp/out"; check
! update_check "$dir" "$tmp/other.pub" > "$tmp/out"; check
grep -q "signature does not check" "$tmp/out"; check
! update_check "$dir" "$tmp/none.pub" > "$tmp/out"; check
grep -q "no key" "$tmp/out"; check
# A changed manifest: its signature no longer checks.
cp "$dir/manifest.json" "$tmp/manifest.json"
sed -i 's/"version": "2026.12.1"/"version": "2026.12.9"/' "$dir/manifest.json"
! update_check "$dir" "$tmp/key.pub" > "$tmp/out"; check
grep -q "signature does not check" "$tmp/out"; check
cp "$tmp/manifest.json" "$dir/manifest.json"
# A changed tree, of the same size: refused.
printf 'the build TREE' | gzip -n > "$dir/tree.tar.gz"
! update_check "$dir" "$tmp/key.pub" > "$tmp/out"; check
grep -q "tree.tar.gz is not the one" "$tmp/out"; check
# A newer format, signed: this recovery does not read it.
sed -i 's/"format": 1/"format": 2/' "$dir/manifest.json"
sign "$tmp/key.pem"
! update_check "$dir" "$tmp/key.pub" > "$tmp/out"; check
grep -q "newer recovery" "$tmp/out"; check
# No signature at all.
rm "$dir/manifest.json.sig"
! update_check "$dir" "$tmp/key.pub" > "$tmp/out"; check
grep -q "no manifest or no signature" "$tmp/out"; check

# An update as overpressure/update.py makes and signs it checks here: the shell reads Python's canonical layout.
if python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2> /dev/null; then
	made=$tmp/made
	mkdir -p "$tmp/src/overpressure"
	printf 'echo build\n' > "$tmp/src/overpressure/build.sh"
	PYTHONPATH=. python3 - "$tmp/src" "$made" "$tmp/key.pem" << 'PYEOF'
import sys
from pathlib import Path

from overpressure import update

src, out, key = (Path(a) for a in sys.argv[1:4])
build = update.Build(
    sources=(("overpressure", src / "overpressure"),), epoch=1796167985, commit="2026.12.1-0-gabc",
    kernel={"Image.gz": "c" * 64, "sm8250-pico4-phoenix.dtb": "d" * 64},
)
update.make(build, out, headset="phoenix", version="2026.12.1", overpressure="2026.12.1", overpressure_commit="e" * 40)
update.sign(out, key)
PYEOF
	[ "$(update_check "$made" "$tmp/key.pub" phoenix)" = "update phoenix 2026.12.1" ]; check
	[ "$(update_kernel "$made/manifest.json" | tr '\n' ' ')" = "Image.gz $(printf 'c%.0s' $(seq 64)) sm8250-pico4-phoenix.dtb $(printf 'd%.0s' $(seq 64)) " ]; check
	[ "$(update_value "$made/manifest.json" recovery)" = "$(PYTHONPATH=. python3 -c 'from overpressure import update; print(update.RECOVERY)')" ]; check
fi
echo "Update check: $checks checks passed"
