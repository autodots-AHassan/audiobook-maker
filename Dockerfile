# Audiobook Maker web server for Linux hosts.
# Speech uses eSpeak NG here; on macOS run `audiobook-web` directly for macOS voices.
#
#   docker build -t audiobook-maker .
#   docker run -p 8000:8000 -v audiobook-data:/data audiobook-maker

FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends espeak-ng ffmpeg poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE THIRD-PARTY-NOTICES.md MANIFEST.in CHANGELOG.md ./
COPY audiobook_maker ./audiobook_maker
RUN pip install --no-cache-dir .

RUN useradd --create-home audiobook && mkdir /data && chown audiobook /data
USER audiobook
VOLUME /data
EXPOSE 8000

CMD ["audiobook-web", "--host", "0.0.0.0", "--port", "8000", "--data-dir", "/data"]
