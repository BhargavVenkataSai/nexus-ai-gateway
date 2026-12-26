FROM node:26.15.1-bookworm-slim@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214 AS dependencies
WORKDIR /web
COPY package*.json ./
RUN npm ci --engine-strict --no-audit --no-fund
COPY . .

FROM dependencies AS checks
CMD ["npm", "test"]

FROM dependencies AS build
RUN npm run build

FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 AS runtime
RUN mkdir -p /data /config && chown -R 10001:10001 /data /config
COPY --from=build /web/dist /srv
COPY Caddyfile /etc/caddy/Caddyfile
USER 10001:10001
EXPOSE 8443
