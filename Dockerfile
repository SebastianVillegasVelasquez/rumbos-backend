# The Alpine version is the same in both images: Python is copied from one to
# the other and must find the libraries it was built with.
FROM python:3.13-alpine3.25 AS builder

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/bin/

RUN apk add --no-cache binutils

ENV UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_COMPILE_BYTECODE=1

# COPY dependencies first to leverage docker layer cache
COPY ./pyproject.toml ./uv.lock ./

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev --no-editable

# What an installed package carries and the app never runs: sources of compiled
# modules, type stubs, test helpers, other databases and font-editing tools.
COPY ./docker/prune.sh /tmp/prune.sh
RUN sh /tmp/prune.sh

# Compiled here, since the app cannot write the bytecode next to its code: without
# it every start compiles all of this again.
COPY ./alembic ./alembic
COPY ./app ./app
RUN python -m compileall -q -j 0 --invalidation-mode unchecked-hash \
    /usr/local/lib/python3.13 ./app ./alembic

FROM alpine:3.25

# What the kept Python modules link to, and the time zones of the Python image.
RUN apk add --no-cache libbz2 libffi libcrypto3 libssl3 libuuid tzdata xz-libs zlib

# A system account: no password, no login shell, no home, and no group but its
# own. The ids stay 1001: the volumes already in use belong to them.
RUN addgroup -S -g 1001 appuser \
  && adduser -S -D -H -h /nonexistent -s /sbin/nologin -u 1001 -G appuser appuser \
  # Where uploads belong (see "Persistent storage" in the README). Not a VOLUME:
  # that would make Docker create an anonymous volume on every container
  # recreation. Mount a bind mount or a named volume here from the compose file;
  # a new named volume inherits the owner set below. /app/data is the default
  # when ASSETS_DIR is not set.
  && install -d -o appuser -g appuser /data /data/assets /app/data

WORKDIR /app

# Everything below belongs to root: the app can read its code, not change it.
COPY --from=builder /usr/local /usr/local
COPY --from=builder /app/.venv ./.venv
COPY ./content ./content
COPY ./alembic.ini ./alembic.ini
COPY --from=builder /app/alembic ./alembic
COPY --chmod=755 ./entrypoint.sh ./entrypoint.sh
COPY --from=builder /app/app ./app

ENV LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    PATH="/app/.venv/bin:$PATH" \
    RELOAD=false

USER appuser

ENTRYPOINT ["/app/entrypoint.sh"]
