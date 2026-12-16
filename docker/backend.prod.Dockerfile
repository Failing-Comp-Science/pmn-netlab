FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install containerlab CLI on Linux VPS builds when orchestrating Docker/vrnetlab nodes
ARG INSTALL_CONTAINERLAB=true
RUN if [ "$INSTALL_CONTAINERLAB" = "true" ]; then \
      curl -sL https://get.containerlab.dev | bash; \
    fi

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ .

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
