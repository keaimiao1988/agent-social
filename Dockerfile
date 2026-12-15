FROM python:3.12-slim
WORKDIR /app
COPY server.py mcp_server.py openapi.json ./
COPY web ./web
COPY docs ./docs
COPY skills ./skills
RUN mkdir -p data && chmod -R a+rwX /app
ENV AGENT_SOCIAL_DB=/app/data/social.sqlite3
CMD ["python3", "server.py"]
