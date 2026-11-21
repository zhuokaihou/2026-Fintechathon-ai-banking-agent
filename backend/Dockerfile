FROM python:3.11-slim

WORKDIR /app

# 安装系统依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc postgresql-client \
    && rm -rf /var/lib/apt/lists/*

# 安装 Python 依赖
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
ARG INSTALL_MARKET_DATA=true
COPY backend/requirements-market.txt .
RUN if [ "$INSTALL_MARKET_DATA" = "true" ]; then pip install --no-cache-dir -r requirements-market.txt; fi

# Separate layer preserves the existing bank/market dependency build cache.
COPY backend/requirements-guardrails.txt .
RUN pip install --no-cache-dir --only-binary=:all: -r requirements-guardrails.txt && pip check

# 复制应用代码
COPY backend/ ./backend/
COPY config/ ./config/
COPY scripts/ ./scripts/
COPY data/wealth/ ./data/wealth/
ARG SOURCE_REVISION=unknown
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
ENV SOURCE_REVISION=$SOURCE_REVISION
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENV NEMO_GUARDRAILS_NO_USAGE_STATS=1

EXPOSE 8000

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
