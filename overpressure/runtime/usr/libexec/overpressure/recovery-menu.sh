# SPDX-License-Identifier: Unlicense
# shellcheck shell=dash
# The recovery menu's decisions (sourced: recovery-menu, and the host tests): which items a screen has, where a key
# moves the selection, what a selected item does, and the screen description the headset's screen program (OP_UI)
# draws. No state of their own: recovery-menu keeps it.
#
# The screen description, one field per line (docs/runtime.md, "The recovery menu"):
#   title TEXT        the screen's title
#   text TEXT         a line of text (several in order)
#   item ID LABEL     a selectable item
#   off ID LABEL      an item shown but not selectable
#   selected ID       the selected item
#   danger ID         the item destroys something (drawn as a warning when selected)
#   warning           the screen warns: its title and bar in the warning colour
#   spinner           something runs
#   progress PERCENT  how far it is
#   hint TEXT         how the keys work, at the bottom

# menu_items STATE STAGED: the items of STATE, one "ID|kind|LABEL" per line (kind: item or off). STAGED: 1 when an
# update is staged and checked (Apply update selectable).
menu_items() {
	case "$1" in
	menu)
		echo "reboot|item|Reboot system"
		echo "bootloader|item|Reboot to bootloader"
		if [ "$2" = 1 ]; then echo "apply|item|Apply update"; else echo "apply|off|Apply update"; fi
		echo "wipe|item|Factory reset"
		echo "poweroff|item|Power off"
		;;
	confirm-wipe)
		echo "no|item|Cancel"
		echo "yes|item|Erase data"
		;;
	failed-retry)
		echo "retry|item|Try again"
		echo "menu|item|Back to menu"
		;;
	failed | done | pc-done)
		echo "menu|item|Back to menu"
		;;
	done-wipe)
		echo "reboot|item|Reboot system"
		echo "menu|item|Back to menu"
		;;
	esac
}

# menu_first STATE STAGED: the item selected when STATE shows (confirm-wipe: Cancel).
menu_first() {
	menu_items "$1" "$2" | awk -F'|' '$2 == "item" {print $1; exit}'
}

# menu_move STATE STAGED SELECTED up|down: the selection after the key; past the last item it goes on at the first
# and past the first at the last, and it skips items that cannot be selected.
menu_move() {
	menu_items "$1" "$2" | awk -F'|' -v sel="$3" -v dir="$4" '
		{ id[NR] = $1; on[NR] = ($2 == "item"); if ($1 == sel) at = NR }
		END {
			if (!at) { for (i = 1; i <= NR; i++) if (on[i]) { print id[i]; exit } exit }
			step = dir == "up" ? -1 : 1
			for (n = 1; n < NR; n++) {
				i = (at - 1 + n * step + n * NR) % NR + 1
				if (on[i]) { print id[i]; exit }
			}
			print sel
		}'
}

# menu_action STATE SELECTED: what a press of select does: "go STATE" (another screen), or one of reboot,
# bootloader, poweroff, wipe, apply, retry.
menu_action() {
	case "$1:$2" in
	menu:reboot | done-wipe:reboot) echo reboot ;;
	menu:bootloader) echo bootloader ;;
	menu:poweroff) echo poweroff ;;
	menu:apply) echo apply ;;
	menu:wipe) echo "go confirm-wipe" ;;
	confirm-wipe:yes) echo wipe ;;
	confirm-wipe:no) echo "go menu" ;;
	failed-retry:retry) echo retry ;;
	*:menu) echo "go menu" ;;
	*) echo none ;;
	esac
}

# menu_progress < OUTPUT: an install's progress in per cent from its last progress line: the build's "progress N/M"
# steps take 5 to 90, the install's own "progress PERCENT" the rest; nothing without one.
menu_progress() {
	awk '/^progress [0-9]+(\/[0-9]+)?([: ]|$)/ { last = $2 }
		END {
			sub(/:$/, "", last)
			if (last == "") exit
			if (split(last, p, "/") == 2) { if (p[2] > 0) print int(5 + 85 * p[1] / p[2]) }
			else print last + 0
		}'
}

# menu_clears BOOTMODE: whether leaving the recovery clears misc's bootloader message first (BOOTMODE: what
# overpressure-install status names). Any message starts the recovery again; the owner chose to leave it, as
# Android's recovery clears the message when it ends.
menu_clears() {
	case "$1" in
	'' | normal) return 1 ;;
	*) return 0 ;;
	esac
}

# menu_screen STATE SELECTED STAGED NAME STOCK [REASON] [PROGRESS]: the screen description of STATE. NAME: the
# headset's (OP_NAME), STOCK: its stock system's (OP_STOCK), REASON: a failure's one line, PROGRESS: per cent.
menu_screen() {
	local state=$1 selected=$2 staged=$3 name=$4 stock=$5 reason=${6:-} progress=${7:-}
	case "$state" in
	menu)
		echo "title overpressure recovery"
		echo "text $name"
		;;
	confirm-wipe)
		echo "title Erase your data?"
		echo "text Games, accounts and Wi-Fi are erased."
		echo "text The system and $stock's files stay."
		echo "warning"
		echo "danger yes"
		;;
	connected)
		echo "title Connected to a computer"
		echo "text The computer is working on the headset."
		echo "spinner"
		;;
	pc-done)
		echo "title Done"
		echo "text The computer is no longer working on the headset."
		;;
	wiping)
		echo "title Erasing data"
		echo "text Keep the headset switched on."
		echo "warning"
		echo "spinner"
		;;
	installing)
		echo "title Installing update"
		echo "text Keep the headset switched on."
		echo "spinner"
		[ -z "$progress" ] || echo "progress $progress"
		# Its steps take unequal time, so the bar can rest for a while: the whole install's rough length (measured
		# about 6 minutes with everything staged), as a label at the bottom.
		echo "hint This may take up to 10 minutes."
		;;
	done-wipe)
		echo "title Data erased"
		echo "text The system starts as after a fresh install."
		;;
	done)
		echo "title Done"
		echo "text The system starts in a few seconds."
		;;
	failed | failed-retry)
		echo "title Failed"
		echo "text ${reason:-Something went wrong.}"
		;;
	esac
	menu_items "$state" "$staged" | while IFS='|' read -r id kind label; do
		echo "$kind $id $label"
	done
	[ -z "$selected" ] || echo "selected $selected"
	[ -z "$(menu_first "$state" "$staged")" ] || echo "hint Volume to move, power to select"
}
