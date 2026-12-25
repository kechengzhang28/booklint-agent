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
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/src/ src/
COPY --from=ui /build/backend/src/booklint/static/ src/booklint/static/
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim
WORKDIR /app
RUN mkdir /data && chown 10001:10001 /data
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "booklint.app:app", "--host", "0.0.0.0", "--port", "8000"]
