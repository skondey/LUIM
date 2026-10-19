#!/bin/sh
# Reference solution (documents): must pass validators/documents.sh.
set -e
cat > /workspace/memo.md <<'MD'
# Memo

## To

Head of Operations

## From

Alex Morgan, Operations Analyst

## Subject

Moving the weekly stock count from Friday to Monday morning

## Summary

The weekly stock count currently runs on Friday afternoon. Over the last two
months the count finished late on six of eight Fridays because deliveries
arrive at the same time. Late counts delay the purchase orders that suppliers
need before the weekend, and two orders were missed in total. Staff overtime
for the count has also grown by about a third.

## Recommendation

Run the stock count on Monday at eight, before the first delivery window. The
warehouse is quiet then, so the count should finish within two hours, and
purchase orders can still reach suppliers on Monday. We should trial the change
for four weeks, track finish times and missed orders, and review the result
with the warehouse team at the end of the trial.
MD
