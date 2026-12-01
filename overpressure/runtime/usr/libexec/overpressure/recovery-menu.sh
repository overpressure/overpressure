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
#   spinner           something runs
#   progress PERCENT  how far it is

# menu_items STATE STAGED: the items of STATE, one "ID|kind|LABEL" per line (kind: item or off). STAGED: 1 when an
# update is staged and checked (Apply update selectable).
menu_items() {
	case "$1" in
	menu)
		echo "reboot|item|Reboot system now"
		echo "bootloader|item|Reboot to bootloader"
		if [ "$2" = 1 ]; then echo "apply|item|Apply update"; else echo "apply|off|Apply update"; fi
		echo "wipe|item|Wipe data (factory reset)"
		echo "poweroff|item|Power off"
		;;
	confirm-wipe)
		echo "no|item|No"
		echo "yes|item|Yes, wipe data"
		;;
	failed-retry)
		echo "retry|item|Try again"
		echo "menu|item|Back to menu"
		;;
	failed | done | pc-done)
		echo "menu|item|Back to menu"
		;;
	done-wipe)
		echo "reboot|item|Reboot system now"
		echo "menu|item|Back to menu"
		;;
	esac
}

# menu_first STATE STAGED: the item selected when STATE shows (confirm-wipe: No).
menu_first() {
	menu_items "$1" "$2" | awk -F'|' '$2 == "item" {print $1; exit}'
}

# menu_move STATE STAGED SELECTED up|down: the selection after the key; it stops at the ends and skips items that
# cannot be selected.
menu_move() {
	menu_items "$1" "$2" | awk -F'|' -v sel="$3" -v dir="$4" '
		{ id[NR] = $1; on[NR] = ($2 == "item"); if ($1 == sel) at = NR }
		END {
			if (!at) { for (i = 1; i <= NR; i++) if (on[i]) { print id[i]; exit } exit }
			step = dir == "up" ? -1 : 1
			for (i = at + step; i >= 1 && i <= NR; i += step) if (on[i]) { print id[i]; exit }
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

# menu_screen STATE SELECTED STAGED NAME STOCK [REASON] [PROGRESS]: the screen description of STATE. NAME: the
# headset's (OP_NAME), STOCK: its stock system's (OP_STOCK), REASON: a failure's one line, PROGRESS: per cent.
menu_screen() {
	local state=$1 selected=$2 staged=$3 name=$4 stock=$5 reason=${6:-} progress=${7:-}
	case "$state" in
	menu)
		echo "title $name recovery"
		echo "text Volume up and down move. Power selects."
		;;
	confirm-wipe)
		echo "title Wipe data?"
		echo "text Your games, accounts and settings on the headset are erased."
		echo "text The system, $stock's files and your SSH keys stay."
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
		echo "title Wiping data"
		echo "text Keep the headset on."
		echo "spinner"
		;;
	installing)
		echo "title Installing update"
		echo "text Keep the headset on."
		echo "spinner"
		[ -z "$progress" ] || echo "progress $progress"
		;;
	done-wipe)
		echo "title Data wiped"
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
}
