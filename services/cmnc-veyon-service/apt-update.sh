#!/bin/sh
set -eu

for delay in 5 15 30; do
    if apt-get -o Acquire::Retries=3 --error-on=any update; then
        exit 0
    fi
    printf 'APT index refresh failed; retrying in %s seconds.\n' "$delay" >&2
    sleep "$delay"
done

exec apt-get -o Acquire::Retries=3 --error-on=any update
