# syntax=docker/dockerfile:1.7
# Official Docker images via a mirror. Default ECR Public (AWS); CI passes mirror.gcr.io/library
# because anonymous ECR Public pulls from shared GitHub runner IPs hit its data limit (429).
ARG BASE_REGISTRY=public.ecr.aws/docker/library
FROM ${BASE_REGISTRY}/node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS build
RUN corepack enable
WORKDIR /app
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
RUN pnpm build

FROM ${BASE_REGISTRY}/node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a
# The runtime only needs `node server.js`: apply OS patches and drop npm/corepack,
# whose bundled dependencies are the main source of scanner findings.
# OS_PATCH_DATE (CI passes today's date) invalidates the build cache for this layer at least
# daily; without it a cached layer keeps shipping packages fixed upstream since.
ARG OS_PATCH_DATE=unset
RUN echo "os patches as of ${OS_PATCH_DATE}" && apk upgrade --no-cache \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
              /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack /opt/yarn* /usr/local/bin/yarn* \
    && addgroup -S adpilot && adduser -S -G adpilot -u 10001 adpilot
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
COPY --from=build --chown=adpilot:adpilot /app/.next/standalone ./
COPY --from=build --chown=adpilot:adpilot /app/.next/static ./.next/static
COPY --from=build --chown=adpilot:adpilot /app/public ./public
USER adpilot
EXPOSE 3000
CMD ["node", "server.js"]
