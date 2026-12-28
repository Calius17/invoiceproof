FROM node:22-alpine AS build

WORKDIR /frontend

COPY package.json tsconfig.json vite.config.ts index.html ./
COPY src ./src

RUN npm install --no-audit --no-fund && npm run build

FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /frontend/dist /usr/share/nginx/html

EXPOSE 80
