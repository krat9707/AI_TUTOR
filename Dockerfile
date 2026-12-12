# syntax=docker/dockerfile:1

FROM node:24-bookworm-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.14-slim-trixie AS dependencies
ENV VIRTUAL_ENV=/opt/axiom
ENV PATH="/opt/axiom/bin:${PATH}"
WORKDIR /build
COPY pyproject.toml poetry.lock ./
RUN python -m venv /opt/poetry \
    && /opt/poetry/bin/pip install --no-cache-dir poetry==2.3.2 \
    && python -m venv "$VIRTUAL_ENV" \
    && /opt/poetry/bin/poetry install --no-interaction --only main -E postgres -E s3

FROM python:3.14-slim-trixie AS runtime
ENV PATH="/opt/axiom/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHON_DOTENV_DISABLED=1 \
    AXIOM_ENV=production \
    AXIOM_AVATAR_DIR=/var/lib/axiom/avatars \
    AXIOM_UPLOAD_DIR=/var/lib/axiom/uploads
WORKDIR /app
RUN groupadd --gid 10001 axiom \
    && useradd --uid 10001 --gid axiom --create-home axiom \
    && install -d -o axiom -g axiom "$AXIOM_AVATAR_DIR" "$AXIOM_UPLOAD_DIR"
COPY --from=dependencies /opt/axiom /opt/axiom
COPY axiom/ ./axiom/
COPY templates/ ./templates/
COPY static/css/ ./static/css/
COPY static/js/ ./static/js/
COPY --from=frontend /build/static/frontend ./static/frontend
COPY frontend/LICENSE.easyui ./licenses/easyui
USER axiom
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "axiom.asgi:create_asgi_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
