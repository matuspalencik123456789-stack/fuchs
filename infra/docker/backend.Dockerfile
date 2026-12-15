# syntax=docker/dockerfile:1.7
# Official Docker images via a mirror. Default ECR Public (AWS); CI passes mirror.gcr.io/library
# because anonymous ECR Public pulls from shared GitHub runner IPs hit its data limit (429).
ARG BASE_REGISTRY=public.ecr.aws/docker/library
FROM ${BASE_REGISTRY}/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32@sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY alembic ./alembic
COPY alembic.ini ./
RUN uv sync --frozen --no-dev

FROM ${BASE_REGISTRY}/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
# pip is not needed at runtime (dependencies live in /app/.venv) and vendors
# libraries that scanners flag; remove it to shrink the attack surface.
# OS_PATCH_DATE (CI passes today's date) invalidates the build cache for this layer at least
# daily; without it a cached layer keeps shipping packages fixed upstream since.
ARG OS_PATCH_DATE=unset
RUN echo "os patches as of ${OS_PATCH_DATE}" && apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip && rm -rf /root/.cache \
    && useradd --system --uid 10001 --no-create-home adpilot
WORKDIR /app
COPY --from=build --chown=adpilot:adpilot /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER adpilot
EXPOSE 8000
CMD ["uvicorn", "--factory", "adpilot.main_api:app", "--host", "0.0.0.0", "--port", "8000"]
