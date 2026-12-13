# Interlock console: static build served by nginx (unprivileged). Configure at run time
# with INTERLOCK_CP_URL, INTERLOCK_OIDC_AUTHORITY and INTERLOCK_OIDC_CLIENT_ID.
FROM node:22-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.29-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --chmod=755 40-interlock-config.sh /docker-entrypoint.d/40-interlock-config.sh
COPY --from=build /src/dist /usr/share/nginx/html
EXPOSE 8080
