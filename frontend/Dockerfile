# TraceLens dashboard (Next.js standalone server).
#   docker build -t tracelens-frontend frontend
# NODE_IMAGE can point at a mirror, e.g. public.ecr.aws/docker/library/node:20-alpine
ARG NODE_IMAGE=node:20-alpine
FROM ${NODE_IMAGE} AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM ${NODE_IMAGE} AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM ${NODE_IMAGE} AS run
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0 \
    BACKEND_URL=http://backend:8000
RUN addgroup -S tracelens && adduser -S tracelens -G tracelens
COPY --from=build --chown=tracelens:tracelens /app/.next/standalone ./
COPY --from=build --chown=tracelens:tracelens /app/.next/static ./.next/static
COPY --from=build --chown=tracelens:tracelens /app/public ./public
USER tracelens
EXPOSE 3000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
    CMD wget -qO- http://127.0.0.1:3000/api/health >/dev/null || exit 1
CMD ["node", "server.js"]
