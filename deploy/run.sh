#!/bin/sh
# Cloud Run entrypoint.
#   run.sh          Cloud Run job: restore jobs.db from the bucket, hunt once, save jobs.db back.
#   run.sh serve    Cloud Run service: Telegram webhook for instant button taps (instant.py).
#
#   /secrets/env/env          Secret Manager "job-radar-env" (the .env file)
#   /secrets/profile/profile  Secret Manager "job-radar-profile" (profile.yaml)
#   /state                    Cloud Storage bucket: jobs.db + inbox/ (taps saved by the webhook)
set -u
cd /app

set -a
. /secrets/env/env
set +a
PROFILE_YAML="$(cat /secrets/profile/profile)"
export PROFILE_YAML
export JOB_RADAR_STATE=/state JOB_RADAR_INBOX=/state/inbox

if [ "${1:-}" = "serve" ]; then
    exec /app/.venv/bin/job-radar serve
fi

if [ -f /state/jobs.db ]; then
    cp /state/jobs.db data/jobs.db
    echo "Restored jobs.db ($(du -h data/jobs.db | cut -f1))"
else
    echo "No jobs.db in the bucket yet: first run."
fi

/app/.venv/bin/job-radar run "$@"
status=$?

if [ -f data/jobs.db ]; then
    cp data/jobs.db /state/jobs.db.new && mv /state/jobs.db.new /state/jobs.db && {
        echo "Saved jobs.db to the bucket."
        # Taps recorded in this run's jobs.db: safe to remove from the inbox now.
        if [ -f data/inbox-done.txt ]; then
            while IFS= read -r f; do rm -f "$f"; done < data/inbox-done.txt
            echo "Cleared $(wc -l < data/inbox-done.txt | tr -d ' ') recorded taps from the inbox."
        fi
    }
fi
exit $status
