# DDI-Ai Voice Studio (React/Vite) served by nginx.
# Build context must be the REPO ROOT (vite imports ../assets/brand):
#   docker build -f frontend/Dockerfile -t ddi-ai-frontend:latest .

FROM node:20-alpine AS build
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json* ./
# npm ci when a lockfile is committed, otherwise npm install (pins in package.json are exact).
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi
COPY frontend/ ./
COPY assets/brand /src/assets/brand
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/frontend/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1
