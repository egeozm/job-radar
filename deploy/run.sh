#!/bin/sh
# Cloud Run job entrypoint: load secrets, restore jobs.db from the bucket, run, save jobs.db back.
#   /secrets/env/env          Secret Manager "job-radar-env" (the .env file)
#   /secrets/profile/profile  Secret Manager "job-radar-profile" (profile.yaml)
#   /state                    Cloud Storage bucket holding jobs.db
set -u
cd /app

set -a
. /secrets/env/env
set +a
PROFILE_YAML="$(cat /secrets/profile/profile)"
export PROFILE_YAML

if [ -f /state/jobs.db ]; then
    cp /state/jobs.db data/jobs.db
    echo "Restored jobs.db ($(du -h data/jobs.db | cut -f1))"
else
    echo "No jobs.db in the bucket yet: first run."
fi

/app/.venv/bin/job-radar run "$@"
status=$?

if [ -f data/jobs.db ]; then
    cp data/jobs.db /state/jobs.db.new && mv /state/jobs.db.new /state/jobs.db
    echo "Saved jobs.db to the bucket."
fi
exit $status
