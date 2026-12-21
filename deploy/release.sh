#!/usr/bin/env bash
set -euo pipefail

revision="${1:?Provide the tested Git commit}"
cd /srv/icpc

# An older workflow can reach the deployment queue after a newer workflow.
git fetch origin main
if [[ "$(git rev-parse FETCH_HEAD)" != "$revision" ]]; then
    printf 'Skipping %s because origin/main has moved.\n' "$revision"
    exit 0
fi

git checkout --detach "$revision"
.venv/bin/python -m pip install -r requirements.txt gunicorn
sudo -n /usr/bin/systemctl restart icpc.service
curl --fail --silent --show-error --retry 5 --retry-connrefused --max-time 10 \
    http://127.0.0.1:8000/ > /dev/null
