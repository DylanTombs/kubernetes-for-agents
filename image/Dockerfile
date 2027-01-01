FROM node:22-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates python3 \
 && rm -rf /var/lib/apt/lists/* && npm install -g @anthropic-ai/claude-code
COPY run.sh /usr/local/bin/run-agent
RUN chmod 755 /usr/local/bin/run-agent && mkdir /work && chown node /work
USER node
WORKDIR /work
CMD ["run-agent"]
