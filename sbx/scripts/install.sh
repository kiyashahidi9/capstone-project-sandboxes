#!/usr/bin/env bash
# The host installer ships in the penguinbox package (penguinbox install runs it); this keeps the old path working from a clone.
exec bash "$(dirname "${BASH_SOURCE[0]}")/../package/src/penguinbox/install.sh" "$@"
