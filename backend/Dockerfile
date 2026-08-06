# Pinned to 3.12: pyproject declares >=3.12,<3.13 and pymongo's native async driver
# is what Beanie 2.x needs, so the interpreter is not a free choice here.
FROM python:3.12-slim

# uv, not pip: uv.lock is the lockfile in this repo, and `uv sync --frozen` is the
# only install that reproduces it byte for byte.
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Dependencies first, in their own layer. Application code changes on every commit;
# the lockfile does not, so this layer survives and the image rebuilds in seconds.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
RUN uv sync --frozen --no-dev

# Non-root. This also makes the local-disk storage fallback fail loudly instead of
# writing visitor photographs to a container filesystem that dies on restart --
# AZURE_STORAGE_CONNECTION_STRING is not optional in a deployment.
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app

EXPOSE 8000

# HOST defaults to IPv4: asyncio sets IPV6_V6ONLY on every AF_INET6 socket, so
# `--host ::` is IPv6-exclusive and Azure's IPv4 startup probe on 8000 never
# connects. Railway's IPv6 private network needs HOST=:: -- set it there.
# --proxy-headers so slowapi and the audit log see the visitor's address rather
# than the proxy's; see docs/DEPLOYMENT-RAILWAY.md for why --forwarded-allow-ips
# is "*" here and must not be on a publicly routed API.
CMD uvicorn app.main:app --host ${HOST:-0.0.0.0} --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips="*"
