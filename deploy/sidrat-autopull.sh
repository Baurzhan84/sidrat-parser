#!/bin/bash
set -euo pipefail

cd /opt/sidrat-parser

BEFORE=$(git rev-parse HEAD)
git fetch origin master --quiet
git reset --hard origin/master --quiet
AFTER=$(git rev-parse HEAD)

if [ "$BEFORE" != "$AFTER" ]; then
    echo "$(date '+%F %T') updated $BEFORE -> $AFTER" >> /opt/sidrat-parser/autopull.log
    /opt/sidrat-parser/.venv/bin/pip install -r requirements.txt --quiet
    systemctl restart sidrat-parser.service
fi
