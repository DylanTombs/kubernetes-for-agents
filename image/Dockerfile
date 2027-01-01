# One image with every provider's own tool. Build just the ones you use with --build-arg TOOLS="claude gemini"
FROM node:22-slim
ARG TOOLS="claude"
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates python3 curl && rm -rf /var/lib/apt/lists/*
RUN case " $TOOLS " in *" claude "*) npm install -g @anthropic-ai/claude-code;; esac \
 && case " $TOOLS " in *" chatgpt "*) npm install -g @openai/codex;; esac \
 && case " $TOOLS " in *" gemini "*) npm install -g @google/gemini-cli;; esac
COPY run_agent.py /usr/local/bin/run-agent
RUN chmod 755 /usr/local/bin/run-agent && mkdir /work && chown node /work
USER node
RUN case " $TOOLS " in *" grok "*) curl -fsSL https://x.ai/cli/unified/install.sh | bash;; esac
ENV PATH="/home/node/.grok/bin:/home/node/.local/bin:${PATH}"
WORKDIR /work
CMD ["run-agent"]
