#!/bin/sh
set -eu

refresh_indexes() {
    apt-get -o Acquire::Retries=3 -o Acquire::http::No-Cache=true --error-on=any update
}

install_packages() {
    apt-get -o Dir::Cache::archives=/var/cache/cmnc-apt \
        -o Acquire::Retries=3 -y --no-install-recommends "$@"
}

for delay in 5 15 30 0; do
    if refresh_indexes && install_packages --download-only install "$@"; then
        install_packages install "$@"
        exit 0
    else
        status=$?
    fi
    if [ "$delay" -eq 0 ]; then
        exit "$status"
    fi
    printf 'APT index or package download failed; refreshing and retrying in %s seconds.\n' "$delay" >&2
    sleep "$delay"
done
