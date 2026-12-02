# SPDX-License-Identifier: Unlicense
# shellcheck shell=dash
# A headset's signed update in overpressure's recovery (sourced: overpressure-install, and the host tests): the checks
# overpressure/update.py makes on a computer, here with OpenSSL and BusyBox (docs/internals/runtime.md, "Updates").
# The manifest's bytes are canonical, one field per line (update.py's dumps), so once its signature has checked its
# values are read by line: a top-level field is indented by one space, the kernel's files by two.

# update_value MANIFEST NAME: the top-level field NAME's value (a string without its quotes, or a number).
update_value() {
	awk -v key="\"$2\":" 'substr($0, 1, 2) == " \"" && $1 == key { v = $2; gsub(/[",]/, "", v); print v; exit }' "$1"
}

# update_kernel MANIFEST: the kernel's files, "NAME SHA256" per line.
update_kernel() {
	awk '/^ "kernel": [{]/ { k = 1; next } k && /^ [}]/ { exit } k { n = $1; v = $2; sub(/^"/, "", n); sub(/":$/, "", n); gsub(/[",]/, "", v); print n, v }' "$1"
}

# update_signed DIR KEY: whether DIR's manifest.json.sig is manifest.json's, made with KEY's private half (Ed25519).
update_signed() {
	openssl pkeyutl -verify -pubin -inkey "$2" -rawin -in "$1/manifest.json" -sigfile "$1/manifest.json.sig" \
		> /dev/null 2>&1
}

# update_check DIR KEY [CODENAME]: check the update in DIR (manifest.json, manifest.json.sig, tree.tar.gz) against the
# public key KEY, and for CODENAME's headset when given. Prints "update CODENAME VERSION", or the reason it does not
# check and returns 1; nothing is read from the manifest before its signature checked.
update_check() {
	local dir=$1 key=$2 codename=${3:-} manifest=$1/manifest.json tree=$1/tree.tar.gz want size
	if [ ! -f "$manifest" ] || [ ! -f "$dir/manifest.json.sig" ]; then
		echo "the update has no manifest or no signature"
		return 1
	fi
	if [ ! -r "$key" ]; then
		echo "this recovery has no key to check updates with"
		return 1
	fi
	if ! update_signed "$dir" "$key"; then
		echo "the update's signature does not check against this headset's key"
		return 1
	fi
	if [ "$(update_value "$manifest" format)" != 1 ]; then
		echo "the update's manifest has a format this recovery does not read: a newer recovery installs it"
		return 1
	fi
	if [ -n "$codename" ] && [ "$(update_value "$manifest" headset)" != "$codename" ]; then
		echo "the update is for another headset ($(update_value "$manifest" headset))"
		return 1
	fi
	want=$(update_value "$manifest" tree) size=$(update_value "$manifest" tree_bytes)
	if [ ! -f "$tree" ]; then
		echo "the update has no tree.tar.gz"
		return 1
	fi
	if [ "$(wc -c < "$tree" | tr -d ' ')" != "$size" ] || [ "$(sha256sum < "$tree" | cut -d' ' -f1)" != "$want" ]; then
		echo "tree.tar.gz is not the one the manifest names"
		return 1
	fi
	echo "update $(update_value "$manifest" headset) $(update_value "$manifest" version)"
}
