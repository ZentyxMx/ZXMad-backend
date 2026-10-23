FROM python:3.13-slim AS base
# git: worktrees and diffs of the code agent (phase 11.3). MAD_OCR=1 adds Tesseract (Spanish and
# English) for scanned PDFs and document photos (MAD_OCR_ENABLED).
ARG MAD_OCR=""
RUN apt-get update && apt-get install -y --no-install-recommends git       ${MAD_OCR:+tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng}     && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:0.12.18 /uv /usr/local/bin/uv
WORKDIR /app
# Optional extras, e.g. MAD_EXTRAS=otel for OpenTelemetry traces.
ARG MAD_EXTRAS=""
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project ${MAD_EXTRAS:+--extra $MAD_EXTRAS}
COPY mad_api ./mad_api
COPY skill-packs/ecc ./skill-packs/ecc
RUN uv sync --frozen --no-dev ${MAD_EXTRAS:+--extra $MAD_EXTRAS}

RUN useradd --create-home --uid 10001 mad && mkdir -p /data/artifacts /data/mcp /work/mirrors /work/home && chown -R mad /data /work
USER mad
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz').status==200 else 1)"
CMD ["uvicorn", "--factory", "mad_api.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
