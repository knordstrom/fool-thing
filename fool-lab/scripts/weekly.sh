#!/usr/bin/env bash
# The weekly job: pull new mail, rebuild features and labels, retrain, re-score.
# Install with: crontab -e    then add the line the Pipeline page prints.
set -euo pipefail
cd "$(dirname "$0")/.."
exec ../.venv/bin/python -m foollab weekly
