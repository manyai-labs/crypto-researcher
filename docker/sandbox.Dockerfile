# Hardened Air-Gapped Deterministic Runtime Image (Gates V3.1, V3.3)
# Used by both `data-proxy` (egress + internal) and `sandbox` (--network=internal, :ro vault, zero API keys).
FROM python:3.13-slim

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin crux-sandbox \
    && mkdir -p /app /vault /out /runtime/ledger \
    && chown -R crux-sandbox:crux-sandbox /app /out /runtime

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY scripts ./scripts

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

USER crux-sandbox
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CRUX_SANDBOX_MODE=1 \
    CRUX_VAULT_DIR=/vault \
    CRUX_OUT_DIR=/out

ENTRYPOINT ["python", "-m", "crux.verifiers.runner"]
