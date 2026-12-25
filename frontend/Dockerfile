# Retrivex web server: the standalone build of Next.js. The build context is `frontend/`.
FROM node:22-slim AS build
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm install --global pnpm@10.29.1
WORKDIR /app
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY . .
RUN pnpm build

FROM node:22-slim
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
WORKDIR /app
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
# Without the preload Node cuts an upload that takes more than 5 minutes.
COPY --from=build /app/server-preload.mjs ./
USER node
EXPOSE 3000
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --start-interval=2s --retries=6 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/login').then((r) => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
CMD ["node", "--import", "./server-preload.mjs", "server.js"]
