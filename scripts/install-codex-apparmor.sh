#!/bin/sh
# Run as root on the Docker host before starting the stateful API.
set -eu
project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
install -m 0644 "$project_dir/security/codex.apparmor" /etc/apparmor.d/cv-docker-codex
apparmor_parser -r -K /etc/apparmor.d/cv-docker-codex
