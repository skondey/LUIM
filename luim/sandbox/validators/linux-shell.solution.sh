#!/bin/sh
# Reference solution (linux-shell): must pass validators/linux-shell.sh.
set -e
cd /workspace
mkdir -p reports
grep -c ERROR logs/app.log > reports/error_count.txt
printf '#!/bin/sh\ngrep -c ERROR /workspace/logs/app.log\n' > count_errors.sh
chmod +x count_errors.sh
