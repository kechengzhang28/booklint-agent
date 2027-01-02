FROM node:24-slim AS ui
WORKDIR /build/frontend
RUN npm install -g pnpm@11.25.0
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

FROM python:3.12-slim AS build
RUN pip install --no-cache-dir uv==0.12.6
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/
COPY evaluation/pyproject.toml evaluation/
RUN uv sync --locked --package booklint-agent --no-dev --no-install-workspace
COPY backend/src/ backend/src/
COPY --from=ui /build/backend/src/booklint/static/ backend/src/booklint/static/
RUN uv sync --locked --package booklint-agent --no-dev --no-editable

FROM python:3.12-slim AS validator
ADD --checksum=sha256:33350c61038e71dfb3d45a76aed04bf5481e6d5500cb780f6e98db8bbd15a28c https://github.com/w3c/epubcheck/releases/download/v5.4.0/epubcheck-5.4.0.zip /tmp/check.zip
RUN python -m zipfile -e /tmp/check.zip /opt

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends default-jre-headless && rm -rf /var/lib/apt/lists/*
COPY --from=validator /opt/epubcheck-5.4.0 /opt/epubcheck
ENV EPUBCHECK_JAR=/opt/epubcheck/epubcheck.jar
WORKDIR /app
RUN mkdir /data /opt/booklint-plan && chown 10001:10001 /data /opt/booklint-plan && chmod 700 /opt/booklint-plan
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
COPY LICENSE /app/LICENSE
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "booklint.app:app", "--host", "0.0.0.0", "--port", "8000"]
