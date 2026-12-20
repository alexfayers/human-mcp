FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS builder

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /app/packages/human-mcp
COPY packages/human-mcp/pyproject.toml packages/human-mcp/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE /app/
COPY packages/human-mcp/hatch_build.py ./
COPY packages/human-mcp/src src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7

COPY --from=builder /app/packages/human-mcp/.venv /app/packages/human-mcp/.venv

RUN useradd --uid 1000 --create-home human && mkdir /data && chown human /data
USER human

ENV PATH="/app/packages/human-mcp/.venv/bin:$PATH" \
    HUMAN_MCP_HOST=0.0.0.0 \
    HUMAN_MCP_DATA_DIR=/data
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --start-period=5s CMD ["human-mcp", "health"]

CMD ["human-mcp", "remote"]
