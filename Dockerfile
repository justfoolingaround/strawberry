FROM node:22-slim AS frontend
WORKDIR /app/webui/frontend
COPY webui/frontend/package.json webui/frontend/package-lock.json ./
RUN npm ci
COPY webui/frontend ./
RUN mkdir -p ../src/strawberry_webui && npm run build

FROM python:3.12-slim AS runtime
COPY --from=ghcr.io/astral-sh/uv:0.9.11 /uv /usr/local/bin/uv
# yt-dlp solves YouTube's challenges in a JavaScript runtime
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
RUN apt-get update \
    && apt-get install -y --no-install-recommends libfontconfig1 libegl1 libgl1 libgles2 libglib2.0-0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY webui/pyproject.toml webui/README.md ./webui/
COPY webui/src ./webui/src
COPY cli/pyproject.toml ./cli/
COPY cli/src ./cli/src
COPY --from=frontend /app/webui/src/strawberry_webui/static ./webui/src/strawberry_webui/static
RUN uv sync --frozen --no-dev --group apps --all-packages \
    # sites change weekly: every image build takes the newest yt-dlp, not the locked one
    && uv pip install --python /opt/venv/bin/python --upgrade --prerelease allow "yt-dlp[default,curl-cffi]"
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1
RUN useradd --system --create-home --uid 10001 strawberry \
    && mkdir -p /data /media && chown strawberry /data
USER strawberry
VOLUME ["/data"]
EXPOSE 8080
CMD ["strawberry-webui"]
