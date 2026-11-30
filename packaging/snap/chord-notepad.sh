#!/bin/sh
# Inside the snap, XDG_RUNTIME_DIR points at a per-snap folder, so libpulse
# can't find the user's PulseAudio/PipeWire socket on its own.
if [ -z "$PULSE_SERVER" ]; then
    export PULSE_SERVER="unix:/run/user/$(id -u)/pulse/native"
fi
# The same for the Wayland socket: libwayland takes
# an absolute WAYLAND_DISPLAY.
case "$WAYLAND_DISPLAY" in
    "" | /*) ;;
    *) export WAYLAND_DISPLAY="/run/user/$(id -u)/$WAYLAND_DISPLAY" ;;
esac
# snapd points HOME at the snap's own folder but passes the session's
# XDG_CONFIG_HOME, XDG_DATA_HOME and XDG_CACHE_HOME through, and the home
# plug can't reach the real home's top-level hidden folders (~/.config,
# ~/.local/share): the app couldn't make its settings folder there. Such a
# value is dropped, so the folders are the ones under HOME, where they are
# for everyone without it; nothing was ever saved at the dropped path. Any
# other value stays: a visible folder, or snapd's own (its experimental
# ~/.snap/data layout sets them inside SNAP_USER_DATA).
out_of_reach() {
    case "$1" in
        "$SNAP_USER_DATA"/* | "$SNAP_USER_COMMON"/*) return 1 ;;
        "$SNAP_REAL_HOME"/.*) return 0 ;;
        *) return 1 ;;
    esac
}
if [ -n "$SNAP_REAL_HOME" ]; then
    if out_of_reach "$XDG_CONFIG_HOME"; then unset XDG_CONFIG_HOME; fi
    if out_of_reach "$XDG_DATA_HOME"; then unset XDG_DATA_HOME; fi
    if out_of_reach "$XDG_CACHE_HOME"; then unset XDG_CACHE_HOME; fi
fi
app="$SNAP/share/chord-notepad/"
export PYTHONPATH="${app}core:${app}desktop${PYTHONPATH:+:$PYTHONPATH}"
exec "$SNAP/bin/python3" -m chordnotepad_desktop "$@"
