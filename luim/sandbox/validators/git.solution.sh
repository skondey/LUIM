#!/bin/sh
# Reference solution (git): must pass validators/git.sh.
set -e
cd /workspace
git config --global user.name "DDI Sandbox"
git config --global user.email "sandbox@example.com"
git init -q
git add notes.txt README.md
git commit -q -m "Add project notes"
git switch -q -c feature
echo "Hello from the feature branch" > greeting.txt
git add greeting.txt
git commit -q -m "Add greeting"
