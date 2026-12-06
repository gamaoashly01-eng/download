FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir --upgrade yt-dlp

WORKDIR /app
COPY downloader_server.py .
COPY ["vidoe downloader.html", "./vidoe downloader.html"]
COPY ["vidoe compressor.html", "./vidoe compressor.html"]

ENV PORT=8765
EXPOSE 8765

CMD ["python", "downloader_server.py"]
