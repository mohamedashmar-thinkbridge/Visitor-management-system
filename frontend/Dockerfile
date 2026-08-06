FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# Both of these are build-time, and neither can be corrected by an app setting on the
# running container:
#   NEXT_PUBLIC_API_URL is inlined into the client bundle. A relative "/api" is the same
#     value in every environment, so there is nothing per-deploy to get wrong.
#   API_ORIGIN is what turns that "/api" into the real API. `next build` evaluates the
#     rewrite in next.config.ts and freezes the result into .next/routes-manifest.json;
#     output: "standalone" ships no next.config, so the server never re-reads the
#     variable. Unset here means no rewrite exists at all and every /api/* request is
#     answered by the Next 404 page -- which surfaces in the browser as "Not Found" on
#     login, with the API itself perfectly healthy.
ARG API_ORIGIN
ENV API_ORIGIN=$API_ORIGIN \
    NEXT_PUBLIC_API_URL=/api \
    NEXT_TELEMETRY_DISABLED=1
# Fail the build rather than ship an image whose every API call 404s. If you are reading
# this because the build stopped here, the pipeline is not passing the argument:
#   docker build --build-arg API_ORIGIN=https://<api-host> ...
# and in Azure Pipelines that means a Docker@2 task with `command: build` -- `buildAndPush`
# silently discards its `arguments` input.
RUN test -n "$API_ORIGIN" || { \
      echo "API_ORIGIN build-arg is required, e.g. --build-arg API_ORIGIN=https://my-api.azurewebsites.net (no trailing slash)" >&2; \
      exit 1; \
    }
RUN npm run build

# Prove the rewrite actually landed instead of trusting that it did. The check above catches
# an empty argument; this catches everything else -- a next.config edit that drops the
# rewrite, a Next upgrade that moves the manifest. It runs at build time, so it needs no
# Azure credentials and no deployed URL, and a green build is the proof that the login path
# works. Cheaper here than as a 404 on someone's login screen.
RUN node -e "const r=require('./.next/routes-manifest.json').rewrites; \
  const hit=[...r.beforeFiles,...r.afterFiles,...r.fallback].find(x=>x.source==='/api/:path*'); \
  if(!hit){console.error('BUILD CHECK FAILED: no /api/:path* rewrite in routes-manifest.json');process.exit(1)} \
  console.log('api rewrite ->',hit.destination)"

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
