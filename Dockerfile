FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY evals ./evals
COPY sandbox ./sandbox
RUN uv sync --frozen --no-dev

RUN useradd --create-home --shell /usr/sbin/nologin opspilot \
    && chown -R opspilot:opspilot /app
USER opspilot

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
CMD ["python", "sandbox/demo.py", "--mock", "--host", "0.0.0.0", "--port", "8000"]
