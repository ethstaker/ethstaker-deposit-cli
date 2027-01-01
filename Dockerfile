FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv

# https://hub.docker.com/_/python
FROM docker.io/library/python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

WORKDIR /app

COPY pyproject.toml uv.lock ./

RUN --mount=from=uv,source=/uv,target=/bin/uv \
    UV_PYTHON_DOWNLOADS=never uv sync --locked --no-install-project --no-dev --no-cache --compile-bytecode

COPY ethstaker_deposit ./ethstaker_deposit

ENV PATH="/app/.venv/bin:$PATH"

ENTRYPOINT [ "python3", "-m", "ethstaker_deposit" ]
