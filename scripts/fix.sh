#!/usr/bin/env bash
# Check ARCHIVE's folder layout and repair it if needed, without unpacking.

# shellcheck source=scripts/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

usage() {
    cat <<EOF
Usage: scripts/fix.sh [-c CONFIG]

Checks that every file listed in the transfer.xml of \$ARCHIVE is where
unpack will look for it. If some were packed under a repeated folder, moves
them back and rewrites \$ARCHIVE; otherwise leaves it untouched. unpack.sh
runs this check itself, so this is only needed to inspect an archive.

  -c, --config FILE   config file (default: transfer.env)
EOF
}

parse_args "$@"
require_uv
load_config

[[ -e "$ARCHIVE" ]] || die "archive not found: $ARCHIVE (run scripts/pack.sh first)"

info "Checking the folder layout of $ARCHIVE"
repair_archive
