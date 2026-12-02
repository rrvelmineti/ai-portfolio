# syntax=docker/dockerfile:1.7
# Rewards Advisor image (ADR 0029): its own image, built from the repository root so it can
# copy `core/` and this product, and nothing else. No Claims code, data or scripts.
#
#   docker build -f products/rewards-advisor/Dockerfile -t rewards-advisor .
#
# The base images and the uv version are the same pinned digests as the root Dockerfile
# (a test keeps them identical). No secrets are passed at build time.

FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS builder
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/app/.venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/app/.python
COPY pyproject.toml uv.lock ./
COPY core core
COPY products/rewards-advisor products/rewards-advisor
# The workspace lists the other products as members; uv needs their manifests to read the
# lockfile, not their code. Only the manifest is copied, and `--package` installs ours alone.
COPY products/claims-onboarding/pyproject.toml products/claims-onboarding/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv sync --frozen --no-default-groups --package rewards-advisor --no-editable

FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS runtime
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip \
    && useradd --system --uid 10001 --user-group --no-create-home --home-dir /app app
WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --from=builder --chown=app:app /app/.python /app/.python
COPY --chown=app:app products/rewards-advisor/start.sh start.sh
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8082
USER 10001:10001
EXPOSE 8082
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT','8082')}/healthz\", timeout=4)"]
CMD ["bash", "start.sh"]
