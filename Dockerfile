FROM ghcr.io/astral-sh/uv:0.11.28 AS uv
FROM python:3.12-slim

COPY --from=uv /uv /uvx /bin/

WORKDIR /app
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    DIN_AGENT_TRANSPORT=streamable-http \
    DIN_AGENT_HOST=0.0.0.0 \
    DIN_AGENT_PORT=8080

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev \
    && groupadd --system --gid 10001 dinagent \
    && useradd --system --uid 10001 --gid dinagent --home-dir /app --no-create-home dinagent \
    && chown -R dinagent:dinagent /app /opt/venv

USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["din-agent"]
