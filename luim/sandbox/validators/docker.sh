#!/bin/sh
# Validator (docker): registry:5000/hello:1 was built and pushed to the sandbox registry.
# Prints {"passed": bool, "checks": [{"name", "passed", "message"}]} and checks real state.
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}

if docker info >/dev/null 2>&1; then
  check daemon true "Docker daemon is reachable"
else
  check daemon false "Cannot reach the Docker daemon (DOCKER_HOST)"
fi

if docker image inspect registry:5000/hello:1 >/dev/null 2>&1; then
  check image_built true "Image registry:5000/hello:1 exists"
else
  check image_built false "Build it with: docker build -t registry:5000/hello:1 ."
fi

if wget -qO- http://registry:5000/v2/hello/tags/list 2>/dev/null | grep -q '"1"'; then
  check image_pushed true "Tag 1 of hello is in the sandbox registry"
else
  check image_pushed false "Push it with: docker push registry:5000/hello:1"
fi

printf '{"passed":%s,"checks":[%s]}\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
