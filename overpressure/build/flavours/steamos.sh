# shellcheck shell=bash
# SPDX-License-Identifier: Unlicense
# The SteamOS flavour's part of build-userspace.sh, sourced by it: Valve's SteamOS as on the Steam Frame, with Valve's
# session, SteamVR and the Steam client (docs/develop/adding-a-headset.md#flavours). The settings and hooks are
# the ones build-userspace.sh names; each hook runs at its point of the common build, with its variables and functions ($B, $T, $PREFIX, in_b,
# in_t, fetch_pacman).
# shellcheck disable=SC2034,SC2154  # build-userspace.sh reads the settings and defines what the hooks use

# The session user, whom steamos-customizations' tmpfiles entries name (the Frame's).
FLAVOUR_USER=steamos
# Valve's session ships plasma.desktop (Plasma in Valve's session: plasma-session.target), and so does Holo's
# plasma-workspace (Plasma alone); the Frame's own Plasma build leaves it out. Valve's copy is installed again over
# Holo's (flavour_base), so that it owns the file as on the Frame. The base root's key covers how it is installed.
FLAVOUR_PACMAN=(--overwrite '*usr/share/wayland-sessions/plasma.desktop')
FLAVOUR_BASE_KEY=(valve-session-owner)
# SteamOS's units for the Frame's own hardware: steamos-dump-info reads the Frame's EEPROM and EFI boot configuration
# (steamos-bootconf), which do not exist here, and then fails; the Frame's USB gadget units would take the controller
# from the headset's own link.
FLAVOUR_MASKS=(steamos-dump-info.service usb-gadget.target usb-ncm-gadget@.service usb-ncm-dnsmasq@.service)
# SteamVR's desktop tools need Qt5 or GLEW; its launcher puts libopenvr_api and libsteam_api on LD_LIBRARY_PATH for
# the rest. Bionic programs and libraries, run in Lepton's Android: SteamVR's Android client, Valve's Android Mesa
# and Vulkan layers. (Python regular expression, joined to the common ones.)
FLAVOUR_ELF_OPTIONAL='|deckard-steamvr-rel /opt/steamvr/bin/linuxarm64/(vrmonitor|overlay_viewer|hellovr_sdl)):'
FLAVOUR_ELF_OPTIONAL+='|^deckard-steamvr-rel /opt/steamvr/[^:]*:\s*(\./)?lib(openvr_api|steam_api)\.so '
FLAVOUR_ELF_OPTIONAL+='|^deckard-steamvr-rel /opt/steamvr/bin/androidarm64/'
FLAVOUR_ELF_OPTIONAL+='|^deckard-(mesa|vulkan-layers)-android-aarch64 '

# flavour_base: in the new base root, after packages.txt: Valve's session package over Holo's plasma.desktop, and
# the Frame's systemd.
flavour_base() {
    fetch_pacman in_b pacman --config "/etc/$PREFIX/pacman.conf" -r /base --cachedir "/var/cache/$PREFIX-pkgs" \
        -S --noconfirm "${FLAVOUR_PACMAN[@]}" "${assumed[@]}" deckard-arch-hotfixes-release-0.3/deckard-steamvr-session
    local owner systemd_version
    owner=$(chroot "$base" /usr/bin/pacman -Qqo /usr/share/wayland-sessions/plasma.desktop)
    [[ $owner == deckard-steamvr-session ]] || { echo "plasma.desktop is $owner's, not Valve's session's" >&2; exit 1; }
    systemd_version=$(chroot "$base" /usr/bin/pacman -Q systemd | cut -d' ' -f2)
    [[ "$systemd_version" == 257.* ]] || { echo "systemd $systemd_version was selected; the image stays on the Frame's 257.x" >&2; exit 1; }
}

# flavour_image: in the image root, after its project packages: adb's protobuf.
flavour_image() {
    # adb (android-platform-tools, with which Lepton installs Android games) was built against
    # protobuf 25; the base has 33. The Frame repository's protobuf 25 libraries go where adb's
    # own libraries are (its RUNPATH), not over the base's; only its libraries are wanted, so its
    # dependencies are not resolved (the ELF check covers what the libraries need).
    local protobuf
    fetch_pacman in_b pacman --config "/etc/$PREFIX/pacman.conf" -r /target --cachedir "/var/cache/$PREFIX-pkgs" \
        -Sw -dd --noconfirm deckard-arch-hotfixes-release-0.3/protobuf >/dev/null
    protobuf=$(cd "$B/var/cache/$PREFIX-pkgs" && ls protobuf-25.*-aarch64.pkg.tar.zst | sort -V | tail -n 1)
    in_b bsdtar -xf "/var/cache/$PREFIX-pkgs/$protobuf" -C /target/usr/lib/aarch64/android \
        --strip-components 2 'usr/lib/libprotobuf.so.25*'
}

# flavour_files: after the headset's files: SteamVR's English keyboard.
flavour_files() {
    # SteamVR's English keyboard has no underscore: its shift plane repeats the number row, and its symbols
    # plane has two tildes (docs/internals/onboarding.md#first-run-setup). The underscore takes the second tilde's
    # place; a layout of Valve's that has an underscore stays as it is.
    python3 - "$T/opt/steamvr/resources/webinterface/dashboard/keyboards/layout_english_overlay.json" <<'EOF'
import json, sys
path = sys.argv[1]
layout = json.load(open(path, encoding="utf-8"))
rows = [row for plane in layout["shiftPlanes"] for row in plane["rows"]]
keys = [key for row in rows for key in row]
tilde = [i for i, key in enumerate(keys) if key == "~"]
if "_" not in keys and len(tilde) == 2:
    last = tilde[1]
    for row in rows:
        if last < len(row):
            row[last] = "_"
            break
        last -= len(row)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(layout, f, ensure_ascii=False, indent="\t")
        f.write("\n")
EOF
}

# flavour_identity: after the session user: steamos-readonly and the host name.
flavour_identity() {
    # SteamOS's steamos-readonly handles a btrfs root only (the image's pacman.conf does not extract it):
    # overpressure-base's for the ext4 image in super, in its place (docs/internals/runtime.md); a headset without
    # the runtime ships its own in its base package.
    local readonly_owner=$PREFIX
    [[ $RUNTIME != 1 ]] || readonly_owner=overpressure
    [[ -x "$T/usr/libexec/$readonly_owner/steamos-readonly" && ! -e "$T/usr/bin/steamos-readonly" ]] || {
        echo "no $readonly_owner steamos-readonly, or Valve's was extracted" >&2
        exit 1
    }
    ln -s "../libexec/$readonly_owner/steamos-readonly" "$T/usr/bin/steamos-readonly"
    echo "$PREFIX-steamos" > "$T/etc/hostname"
}

# flavour_state: after the image's /tmp is emptied: SteamOS's writable state.
flavour_state() {
    # SteamOS keeps writable state on /home and bind-mounts it over /var/log,
    # /var/tmp, /root, ... (steamos-offload.target, before tmpfiles runs). On the
    # Frame the sources persist; here they are created in the image.
    in_t systemd-tmpfiles --create steamos-offload.conf
}

# flavour_system: after the headset's system: the Frame-only units off, and what Valve's session needs.
flavour_system() {
    # Valve's VR session: no display manager (the headset's session package
    # starts the session), and none of the Frame-only system units: the controller
    # radio programmer (a firmware OTA for the Frame's nRF, never to run here),
    # the tracking DSP service, kernel-thread priorities (its script stops at its first
    # entry here; a headset sets its own), v4l2loopback and the debug port forwards. The Frame's codec links
    # (steam-video-codec-setup) stay: a headset's vrdevice_path answers them.
    in_t systemctl mask sddm.service dsp_service.service steamvr-program-ble.service \
        steamvr-set-kernel-thread-priorities.service steamvr-v4l2loopback.service \
        steamvr-web-debug-portforward.service steam-web-debug-portforward.service
    # The session's user units for Frame hardware (the headset-view loopback camera; the
    # proximity microphone mute, which drives the Frame's codec's mixer: a headset's own does it) and
    # the sched_ext CPU scheduler (scx_lavd needs an option Valve's kernel configuration leaves out;
    # steamos-manager offers no scheduler interface here, and the recovery already sets schedutil).
    in_t systemctl --global mask steamvr-v4l2cam.service steamvr-proxmicmute.service steamos-scheduler.service
    # SteamVR's log forwarder (steamvr-logs) imports inotify_simple, which the Frame's
    # package installs for Python 3.12 only. The module is plain Python: the image's
    # Python shares it.
    local python
    python=$(readlink "$T/usr/bin/python3")
    if [[ ! -f "$T/usr/lib/python3.12/site-packages/inotify_simple.py" || ! -d "$T/usr/lib/$python/site-packages" ]]; then
        echo "inotify_simple or $python's site-packages is missing" >&2
        exit 1
    fi
    ln -sfn ../../python3.12/site-packages/inotify_simple.py "$T/usr/lib/$python/site-packages/inotify_simple.py"
    # gamescope's session starts MangoHud's mangoapp, the Steam client's
    # performance overlay (overpressure-mangohud).
    if ! grep -q -- '--mangoapp' "$T/usr/lib/steamos/gamescope-session" || [[ ! -x "$T/usr/bin/mangoapp" ]]; then
        echo "gamescope-session does not start mangoapp, or mangoapp is missing" >&2
        exit 1
    fi
}

# flavour_session: before the headset's session: SteamVR's configuration in the session user's home.
flavour_session() {
    # SteamVR's headset driver is the headset's (its session package's openvrpaths.vrpath and steamvr.vrsettings);
    # the Frame's drivers stay off. steamvr_first_init.sh keeps these files.
    install -d -o 1000 -g 1000 -m 0755 "$T/home/$user/.config/openvr" "$T/home/$user/.local/share/Steam/config" \
        "$T/home/$user/.local/share/Steam/logs" "$T/home/$user/.steam"
    install -o 1000 -g 1000 -m 0644 "$T/usr/share/$PREFIX/openvrpaths.vrpath" "$T/home/$user/.config/openvr/"
    install -o 1000 -g 1000 -m 0644 "$T/usr/share/$PREFIX/steamvr.vrsettings" "$T/home/$user/.local/share/Steam/config/"
    # The Steam client's RUNSTEAM.sh makes these links; SteamVR finds its logs and
    # the Steam folder through them.
    ln -sfn "/home/$user/.local/share/Steam" "$T/home/$user/.steam/steam"
    ln -sfn "/home/$user/.local/share/Steam" "$T/home/$user/.steam/root"
    chown -h 1000:1000 "$T/home/$user/.steam/steam" "$T/home/$user/.steam/root"
    # install -d made the parent directories root's: the session user owns its home.
    chown -R 1000:1000 "$T/home/$user"
    # The compositor's launcher raises its priority (as SteamVR's setup does on
    # desktops); the system's file system keeps file capabilities.
    in_t setcap cap_sys_nice=eip /opt/steamvr/bin/linuxarm64/vrcompositor-launcher
}
