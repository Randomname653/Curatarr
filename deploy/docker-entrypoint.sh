#!/bin/sh
# Start Curatarr as PUID:PGID (default 568:568, TrueNAS SCALE's "apps" user).
#
# Started as root (the default): the data volume is handed to PUID:PGID,
# then the app runs as that user - never as root. Unraid passes PUID=99
# PGID=100 (nobody:users), the owner of its appdata shares.
# Started with --user / user: the process is already that user; nothing is
# changed, the app starts as it is.
set -eu

if [ "$(id -u)" != "0" ]; then
    exec "$@"
fi

PUID="${PUID:-568}"
PGID="${PGID:-568}"
case "$PUID" in ''|*[!0-9]*) echo "PUID must be a number, got '$PUID'" >&2; exit 1 ;; esac
case "$PGID" in ''|*[!0-9]*) echo "PGID must be a number, got '$PGID'" >&2; exit 1 ;; esac
if [ "$PUID" = "0" ]; then
    echo "PUID=0 would run the app as root; pick the uid that owns the data directory" >&2
    exit 1
fi

# Only what is not PUID:PGID's yet: a restart with the same ids touches
# nothing, a large ChromaDB is not rewritten on every start. A share that
# refuses chown (NFS root_squash) gets a warning, the start goes on.
if ! find /app/data \( ! -user "$PUID" -o ! -group "$PGID" \) \
        -exec chown -h "$PUID:$PGID" {} + 2>/dev/null; then
    echo "warning: could not hand every file in /app/data to $PUID:$PGID;" \
         "the app may not be able to write there" >&2
fi

# HOME as an unnamed uid had it before (/): nothing in the app writes there.
export HOME=/
exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all -- "$@"
