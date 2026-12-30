FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl unzip ca-certificates && rm -rf /var/lib/apt/lists/*
# Deno: runtime JS exigido pelo yt-dlp para extrair do YouTube
RUN curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt
COPY app.py .
COPY static ./static
ENV HOST=0.0.0.0 WORK_DIR=/tmp/work
CMD ["python3", "app.py"]
