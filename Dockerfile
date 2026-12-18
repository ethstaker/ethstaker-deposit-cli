FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv

# This image is from python:3.14-slim-trixie (https://hub.docker.com/_/python)
FROM python@sha256:ce40764625a4ff50df3548277632e7f96c4e77fe75fa848aae9885476e7df5a4

WORKDIR /app

COPY pyproject.toml uv.lock ./

RUN --mount=from=uv,source=/uv,target=/bin/uv \
    UV_PYTHON_DOWNLOADS=never uv sync --locked --no-install-project --no-dev --no-cache --compile-bytecode

COPY ethstaker_deposit ./ethstaker_deposit

ENV PATH="/app/.venv/bin:$PATH"

ENTRYPOINT [ "python3", "-m", "ethstaker_deposit" ]
