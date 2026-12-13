FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data

RUN apt-get update && apt-get install -y --no-install-recommends \
        php-cli php-curl php-mbstring php-xml php-zip ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

# packages available to the uploaded scripts as well as to the runner itself
RUN pip install "flask>=3.0,<4" "requests>=2.31,<3" "pyTelegramBotAPI>=4.20,<5"

WORKDIR /app
COPY app.py ./

RUN mkdir -p /data/scripts
EXPOSE 10000
CMD ["python", "app.py"]
