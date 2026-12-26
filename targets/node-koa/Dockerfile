FROM node:22-slim
WORKDIR /app
COPY node-koa/package.json .
RUN npm install --omit=dev --no-audit --no-fund
COPY _lib/node /lib
COPY node-koa/server.js .
EXPOSE 8080
CMD ["node", "server.js"]
