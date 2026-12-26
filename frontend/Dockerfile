FROM node:22.22.0-alpine AS build
WORKDIR /build
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY . .
RUN npm run build

FROM nginx:1.30.1-alpine
RUN sed -i 's/^worker_processes .*/worker_processes 2;/' /etc/nginx/nginx.conf
COPY --from=build /build/dist/ /usr/share/nginx/html/
COPY nginx/dispatch.conf.template /etc/nginx/templates/default.conf.template
EXPOSE 8080
