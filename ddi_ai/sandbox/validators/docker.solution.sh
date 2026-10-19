#!/bin/sh
# Reference solution (docker): must pass validators/docker.sh (Req 16.16).
set -e
cd /workspace
docker build -t registry:5000/hello:1 .
docker push registry:5000/hello:1
