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

# Совет ИИ (ai_council.py): ставится и запускается сам, как только в .env задан токен бота
if grep -qE '^COUNCIL_TELEGRAM_TOKEN=.+' /opt/sidrat-parser/.env 2>/dev/null; then
    UNIT=/etc/systemd/system/ai-council.service
    if ! cmp -s deploy/ai-council.service "$UNIT"; then
        cp deploy/ai-council.service "$UNIT"
        systemctl daemon-reload
        systemctl enable ai-council.service
        systemctl restart ai-council.service
        echo "$(date '+%F %T') ai-council installed" >> /opt/sidrat-parser/autopull.log
    elif [ "$BEFORE" != "$AFTER" ]; then
        systemctl restart ai-council.service
    elif ! systemctl is-active --quiet ai-council.service; then
        systemctl start ai-council.service || true
    fi
fi
