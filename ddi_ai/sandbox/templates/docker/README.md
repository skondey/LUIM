# Build and push an image to the sandbox registry

This sandbox has its own Docker daemon and a private registry at `registry:5000`.
Anything you push here stays inside the sandbox. It is not Docker Hub, so you
do not need an account and nothing is published.

## Tasks

1. Check that you can reach the daemon: `docker info`
2. Build the image described by `Dockerfile` and tag it for the sandbox registry:
   `docker build -t registry:5000/hello:1 .`
3. Push it: `docker push registry:5000/hello:1`
4. Press "Check my work".

## Hints

- `docker images` lists the images you have built.
- The registry name is part of the tag. On a real project you would use
  `docker login` and your Docker Hub user name instead of `registry:5000`.
- The `Dockerfile` starts `FROM scratch`, so the build needs no downloads.
