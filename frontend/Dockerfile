# Luim Voice Studio (React/Vite) served by nginx.
# Build context must be the REPO ROOT (vite imports ../assets/brand and ../discovery/brand_kit.json):
#   docker build -f frontend/Dockerfile -t luim-frontend:latest .

# Base images pinned to a specific version (scripts/check_pins.py; Req 23.6).
FROM node:20.18.1-alpine AS build
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json* ./
# npm ci when a lockfile is committed, otherwise npm install (pins in package.json are exact).
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi
COPY frontend/ ./
COPY assets/brand /src/assets/brand
COPY discovery/brand_kit.json /src/discovery/brand_kit.json
# Default_Branding, the Reference_Design images and the vendored fonts (Vite aliases @branding,
# @luim-assets and the @font-face sheet read them from the repo layout).
COPY config/branding /src/config/branding
COPY design/luim/assets /src/design/luim/assets
COPY assets/fonts /src/assets/fonts
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime
# Patch Alpine packages (Trivy CRITICAL openssl and brotli fixes); the base image runs as uid 101.
USER root
RUN apk upgrade --no-cache
USER 101
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/frontend/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1
