# Audiobook Maker web server for Linux hosts, with Piper voices and eSpeak NG.
# On macOS, run `audiobook-web` directly to use the macOS voices.
#
#   docker build -t audiobook-maker .
#   docker run -p 127.0.0.1:8000:8000 -v audiobook-data:/data audiobook-maker
#
# For a password and HTTPS, use deploy/compose.yaml, which puts Caddy in front.
# PIPER_VOICES lists the Piper voices to build in; leave it empty for eSpeak NG only.

FROM python:3.14-slim

ARG PIPER_VOICES="en_US-lessac-medium"
ENV AUDIOBOOK_MAKER_PIPER_VOICES=/opt/piper-voices

RUN apt-get update \
    && apt-get install -y --no-install-recommends espeak-ng ffmpeg poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE THIRD-PARTY-NOTICES.md MANIFEST.in CHANGELOG.md ./
COPY audiobook_maker ./audiobook_maker
COPY docs ./docs
RUN if [ -n "$PIPER_VOICES" ]; then pip install --no-cache-dir ".[piper]"; \
    else pip install --no-cache-dir .; fi \
    && mkdir -p "$AUDIOBOOK_MAKER_PIPER_VOICES" \
    && if [ -n "$PIPER_VOICES" ]; then audiobook --download-voice $PIPER_VOICES; fi

RUN useradd --create-home audiobook && mkdir /data && chown audiobook /data
USER audiobook
VOLUME /data
EXPOSE 8000

CMD ["audiobook-web", "--host", "0.0.0.0", "--port", "8000", "--data-dir", "/data"]
