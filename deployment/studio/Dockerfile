# Independent pre-prod Studio image, NOT the legacy root demo image.
# Index digests from docker-library/repo-info, retrieved 2026-11-30.
FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS ui
WORKDIR /ui
COPY workspace-ui/package.json workspace-ui/package-lock.json ./
RUN npm ci --ignore-scripts
COPY workspace-ui/index.html workspace-ui/tsconfig*.json workspace-ui/vite.config.ts ./
COPY workspace-ui/src ./src
RUN npm --ignore-scripts run build

FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS python-build
WORKDIR /app/python-2027
RUN pip install --no-cache-dir uv==0.13.9
COPY python-2027/pyproject.toml python-2027/uv.lock python-2027/README.md ./
COPY python-2027/src ./src
RUN UV_PYTHON_DOWNLOADS=never uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/kernel-2027 \
    PATH=/app/python-2027/.venv/bin:$PATH
WORKDIR /app
COPY --from=python-build /app/python-2027/.venv /app/python-2027/.venv
COPY --from=ui /ui/dist /app/workspace-ui/dist
COPY kernel-2027/kernel2027 /app/kernel-2027/kernel2027
COPY memory/store.py memory/retrieval.py /app/memory/
COPY projects/agi-system/core /app/projects/agi-system/core
COPY prompts/agent /app/prompts/agent
COPY research/topics.toml /app/research/topics.toml
COPY config/routing_profiles.yaml /app/config/routing_profiles.yaml
COPY deployment/studio/entrypoint.py /app/entrypoint.py
RUN mkdir -p /data && chown 10001:10001 /data \
    && python -c 'import ai2027_protocol; import kernel2027'
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["python", "/app/entrypoint.py"]
