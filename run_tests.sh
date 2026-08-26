#!/usr/bin/env bash
# Full regression suite. All must pass before publishing any analysis.
set -e
python3 -m psxwatch.test_agp
echo; python3 -m psxwatch.test_forensics
echo; python3 -m psxwatch.test_exposure
echo; python3 -m psxwatch.test_sectors
echo; python3 -m psxwatch.test_verify
