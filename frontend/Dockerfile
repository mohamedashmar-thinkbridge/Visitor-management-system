FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# Baked into the client bundle at build time -- NEXT_PUBLIC_* is inlined, not read at
# runtime. A relative "/api" is what makes that harmless: the value is the same in
# every environment, so there is no per-deploy build argument to get wrong. The
# rewrite in next.config.ts is what turns it into the real API origin.
ENV NEXT_PUBLIC_API_URL=/api \
    NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:22-alpine AS run
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=::
# output: "standalone" traces only the files the server actually needs. public/ and
# .next/static are not copied by that trace and have to come across by hand.
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public
USER node
EXPOSE 3000
CMD ["node", "server.js"]
