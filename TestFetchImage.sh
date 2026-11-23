#!/usr/bin/env bash
set -euo pipefail

# Only attach -it if running in an interactive terminal
TTY_FLAGS=()
if [ -t 0 ] && [ -t 1 ]; then
  TTY_FLAGS=(-it)
fi



sudo docker run --rm -it --name fetch-smoke-test ghcr.io/jesseash/fetch-reader:latest