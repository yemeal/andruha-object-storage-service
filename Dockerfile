# syntax=docker/dockerfile:1
FROM uv-tool AS uv-bin
FROM python-base AS base

RUN apt-get update --error-on=any \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade --yes --with-new-pkgs --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

FROM base AS builder

COPY --from=uv-bin /uv /bin/

ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-dev --frozen

FROM builder AS runtime-files

ARG APP_UID
ARG APP_GID
RUN groupadd --gid "${APP_GID}" appuser \
    && useradd --uid "${APP_UID}" --gid "${APP_GID}" \
        --no-create-home --shell /bin/false appuser
RUN --mount=type=bind,source=scripts/assemble_runtime.py,target=/tmp/assemble_runtime.py \
    python /tmp/assemble_runtime.py /runtime-root .venv

FROM scratch AS runtime

ENV LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src"

COPY --from=runtime-files /runtime-root/ /
WORKDIR /app
COPY --from=builder /app/.venv ./.venv
COPY src/ ./src/

USER appuser

CMD ["python", "-m", "app.entrypoints.http"]
