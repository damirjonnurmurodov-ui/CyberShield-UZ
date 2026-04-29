# CyberShield UZ — to'liq stack
FROM python:3.11-slim

WORKDIR /app

# System packages: androguard, playwright, network tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    curl \
    wget \
    git \
    libxml2-dev \
    libxslt1-dev \
    zlib1g-dev \
    libjpeg-dev \
    libpng-dev \
    && rm -rf /var/lib/apt/lists/*

# Playwright browsers
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN playwright install --with-deps chromium

# App code
COPY bot.py webapp_server.py ./
COPY services/ services/
COPY trap_server/ trap_server/
COPY scripts/ scripts/
COPY .env.example .

RUN chmod +x scripts/start_railway.sh

ENV PYTHONUNBUFFERED=1

CMD ["bash", "scripts/start_railway.sh"]