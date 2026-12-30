FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl unzip ca-certificates git && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh
# PO token provider (script mode) para o yt-dlp não ser barrado como robô
RUN git clone --quiet --depth 1 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /tmp/bgutil \
 && mkdir -p /opt/bgutil && cp -r /tmp/bgutil/server /opt/bgutil/server && rm -rf /tmp/bgutil \
 && cd /opt/bgutil/server && deno install --allow-scripts=npm:canvas --frozen || deno install --frozen
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt
COPY app.py .
COPY static ./static
ENV HOST=0.0.0.0 WORK_DIR=/tmp/work
CMD ["python3", "app.py"]
