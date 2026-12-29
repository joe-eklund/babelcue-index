# Base images are pinned by multi-arch digest, the same ones as Babelcue's.
FROM ghcr.io/astral-sh/uv:0.14@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM dhi.io/python:3.14-debian13-dev@sha256:aa037a954506a3ee21e3006379dca1b10448d7e8a4a7239c43c702388ee7eac5 AS build
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache --compile-bytecode --python python3
COPY app/ app/
RUN python3 -m compileall -q app

# No shell and no package manager from here on.
FROM dhi.io/python:3.14-debian13@sha256:793e51433859329ca0777a8f68596f7ba1b8994468cd907250a750f0d097b1ba
WORKDIR /srv
ENV PATH=/srv/.venv/bin:/usr/local/bin:/usr/bin:/bin PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=build /srv/.venv .venv
COPY --from=build /srv/app app
EXPOSE 8000
CMD ["python", "-m", "app.main"]
