#!/bin/sh
# The authorized_keys entry forces this root-owned command; stdin carries only the selector.
set -eu
printf '%s\n' "${SSH_ORIGINAL_COMMAND-}" |
    /usr/bin/sudo -n -- /usr/bin/python3 -I -B /usr/local/libexec/bili-identity-backup.py export --config /etc/bili-identity-backup/server.json
