FROM node:24-alpine

WORKDIR /app
RUN chown node:node /app
COPY --chown=node:node . /app
USER node
RUN npm ci
CMD ["npm", "run", "test:frontend"]
