# Interlock console: static build served by nginx (unprivileged).
FROM node:22-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
ARG VITE_CP_URL=http://localhost:8000
ARG VITE_OIDC_AUTHORITY=http://localhost:8081/realms/interlock
ARG VITE_OIDC_CLIENT_ID=interlock-console
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.29-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
EXPOSE 8080
