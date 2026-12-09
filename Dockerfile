# The agent and the sandbox in one image: `docker run --env ANTHROPIC_API_KEY triage inject --fault 6`.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY sandbox ./sandbox
COPY faults ./faults
COPY runbook ./runbook
RUN uv sync --frozen --no-dev

RUN useradd --create-home triage && chown -R triage /app
USER triage
ENTRYPOINT ["uv", "run", "--no-sync", "triage"]
CMD ["--help"]
