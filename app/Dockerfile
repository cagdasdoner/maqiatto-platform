# MaQiaTTo web app (account management + broker user/topic configuration).
# Node 14 is kept on purpose: the app's dependency set (node-sass 4.x, mongoose 5.0,
# knex 0.13) predates newer runtimes. Upgrading Node is a separate, code-level task.
FROM node:14-bullseye-slim

WORKDIR /app
ENV NODE_ENV=production \
    PORT=8080

COPY package*.json ./
RUN npm install --production --no-audit --no-fund \
 && npm cache clean --force

# The sass middleware writes compiled CSS into public/ at runtime, so the app files
# are owned by the unprivileged user that runs the process.
COPY --chown=node:node . .
# multer creates uploads/ at startup; the app directory itself must be writable too.
RUN mkdir -p uploads && chown node:node /app uploads

USER node
EXPOSE 8080
CMD ["node", "app.js"]
