# Count errors in a log file

`logs/app.log` is a service log. Use the shell to answer: how many lines are errors?

## Tasks

1. Create a directory called `reports`.
2. Write the number of lines in `logs/app.log` that contain `ERROR` into
   `reports/error_count.txt` (just the number).
3. Create a script `count_errors.sh` that prints that number, and make it executable.
4. Press "Check my work".

## Hints

1. `mkdir` creates directories.
2. `grep -c PATTERN FILE` counts matching lines; `>` writes output to a file.
3. Start the script with `#!/bin/sh`; `chmod +x count_errors.sh` makes it executable.
