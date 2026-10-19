#!/bin/sh
# Validator (linux-shell): reports/error_count.txt and count_errors.sh match the real log.
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}
cd /workspace || { printf '{"passed":false,"checks":[{"name":"workspace","passed":false,"message":"no /workspace"}]}\n'; exit 1; }

expected=$(grep -c ERROR logs/app.log 2>/dev/null)

if [ -d reports ]; then
  check reports_dir true "reports directory exists"
else
  check reports_dir false "Create the reports directory with mkdir"
fi

actual=$(tr -d ' \t\r\n' < reports/error_count.txt 2>/dev/null)
if [ -n "$expected" ] && [ "$actual" = "$expected" ]; then
  check error_count true "reports/error_count.txt has the right count"
else
  check error_count false "reports/error_count.txt should contain only the number of ERROR lines"
fi

if [ -x count_errors.sh ]; then
  check script_executable true "count_errors.sh is executable"
  printed=$(./count_errors.sh 2>/dev/null | tr -d ' \t\r\n')
  if [ -n "$expected" ] && [ "$printed" = "$expected" ]; then
    check script_output true "count_errors.sh prints the right count"
  else
    check script_output false "count_errors.sh should print the number of ERROR lines"
  fi
else
  check script_executable false "Create count_errors.sh and run chmod +x on it"
fi

printf '{"passed":%s,"checks":[%s]}\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
