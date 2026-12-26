#!/bin/sh
# Usage: [DESTDIR=DIR] install.sh install|uninstall
#
# The manifest lists every installed file with its checksum. A file is ours while it still matches;
# nothing else is ever replaced or removed.
set -eu
umask 022
export LC_ALL=C

root=${DESTDIR-}
src=$(dirname -- "$0")
lib=$root/usr/local/lib/honey-game
manifest=$lib/manifest
dirs='usr/local/bin usr/local/lib/honey-game etc/systemd/system etc/motd.d'
temp=.honey-game.new

layout() {
	cat <<'EOF'
honey-game 0755 usr/local/bin/honey-game
server.py 0600 usr/local/lib/honey-game/server.py
game.py 0600 usr/local/lib/honey-game/game.py
mosaic.py 0600 usr/local/lib/honey-game/mosaic.py
relay.py 0600 usr/local/lib/honey-game/relay.py
report.py 0700 usr/local/lib/honey-game/report.py
honey-game.service 0644 etc/systemd/system/honey-game.service
honey-game-relay.service 0644 etc/systemd/system/honey-game-relay.service
honey-game-relay.path 0644 etc/systemd/system/honey-game-relay.path
motd 0644 etc/motd.d/70-honey-game
EOF
}

say() { printf '%s\n' "$1" >&2; }
die() { say "$1"; exit 1; }

# Absent, or a regular file.
plain() { [ ! -L "$1" ] && { [ -f "$1" ] || [ ! -e "$1" ]; }; }

# The manifest line for FILE installed as PATH.
line() { sum=$(sha256sum < "$1"); printf '%s  %s\n' "${sum%% *}" "$2"; }

# PATH is absent, or a file the manifest vouches for.
ours() {
	plain "$root/$1" && { [ ! -e "$root/$1" ] || grep -Fqxs "$(line "$root/$1" "$1")" "$manifest"; }
}

# Refuse before anything changes, or print the new manifest.
check() {
	layout | while read -r name _ path; do
		dest=$root/$path
		[ -f "$src/$name" ] || die "$src/$name is missing: run this from a complete checkout."
		plain "$dest" || die "$dest is not a regular file: move it away, then install again."
		cmp -s "$src/$name" "$dest" || ours "$path" ||
			die "$dest was changed after installation or comes from a version before manifests: remove it first, then install again."
		line "$src/$name" "$path"
	done
}

write_manifest() {
	if [ -f "$manifest" ] && [ "$(cat "$manifest")" = "$1" ]; then return; fi
	rm -f "$lib/$temp"
	(umask 077; printf '%s\n' "$1" > "$lib/$temp")
	mv -f "$lib/$temp" "$manifest"
}

# An interrupted run can leave one of these behind.
sweep() { for dir in $dirs; do rm -f "$root/$dir/$temp"; done; }

case ${1-} in install|uninstall) ;; *) die "Usage: [DESTDIR=DIR] $0 install|uninstall" ;; esac
[ -n "$root" ] || [ "$(id -u)" = 0 ] || die "$lib belongs to root: run this again with sudo."
if [ -L "$lib" ] || { [ -e "$lib" ] && [ ! -d "$lib" ]; }; then
	die "$lib is not a real directory: move it away, then try again."
fi
plain "$manifest" || die "$manifest is not a regular file: move it away, then try again."
known=
if [ -f "$manifest" ]; then
	# This also keeps absolute paths, "..", spaces and wildcards out of the loops below.
	entry="^[0-9a-f]{64}  ($(echo "$dirs" | tr ' ' '|'))/[A-Za-z0-9_-][A-Za-z0-9._-]*\$"
	[ "$(grep -Evc "$entry" "$manifest")" = 0 ] ||
		die "$manifest has an unexpected line, so nothing was changed: remove the installed files and this manifest by hand."
	known=$(cut -c 67- "$manifest" | sort -u)
fi

if [ "$1" = uninstall ]; then
	[ -f "$manifest" ] ||
		die "$manifest does not exist, so nothing was removed: remove a version from before manifests with its own checkout."
	for path in $known; do
		ours "$path" ||
			die "$root/$path was changed or replaced after installation, so nothing was removed: move it away, then uninstall again."
	done
	for path in $known; do rm -f "$root/$path"; done
	sweep
	rm -f "$manifest"
	rmdir "$lib" 2>/dev/null || say "Kept $lib: it holds other files. Remove it by hand if you do not need them."
	exit
fi

new=$(check)
install -d -m 0700 "$lib"
# Until every file is in place, both versions count as ours, so an interrupted run can be repeated.
write_manifest "$({ printf '%s\n' "$new"; [ ! -f "$manifest" ] || cat "$manifest"; } | awk '!seen[$0]++')"
layout | while read -r name mode path; do
	dest=$root/$path
	if cmp -s "$src/$name" "$dest"; then chmod "$mode" "$dest"; continue; fi
	mkdir -p "${dest%/*}"
	install -m "$mode" "$src/$name" "${dest%/*}/$temp"
	mv -f "${dest%/*}/$temp" "$dest"
done
for path in $known; do
	if layout | cut -d ' ' -f 3 | grep -Fqx "$path"; then continue; fi
	if ours "$path"; then
		rm -f "$root/$path"
	else
		say "Kept $root/$path: it was changed after installation and is no longer used. Remove it by hand if you do not need it."
	fi
done
sweep
write_manifest "$new"
