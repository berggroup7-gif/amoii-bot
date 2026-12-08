# Amoii: python-telegram-bot + local telegram-bot-api (--local, files up to 2 GB) + ffmpeg/7zip/unrar
FROM aiogram/telegram-bot-api:latest AS tgapi

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DEBIAN_FRONTEND=noninteractive
RUN sed -i 's/^Components: main$/Components: main non-free/' /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg 7zip unrar curl ca-certificates tini procps \
 && rm -rf /var/lib/apt/lists/*
# telegram-bot-api is a musl (Alpine) binary: ship it with its own musl loader + libs
COPY --from=tgapi /usr/local/bin/telegram-bot-api /opt/tgapi/telegram-bot-api
COPY --from=tgapi /lib /opt/tgapi/lib
COPY --from=tgapi /usr/lib /opt/tgapi/usrlib
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY *.py ./
COPY saverestrict/ ./saverestrict/
COPY deploy/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && mkdir -p /app/bin \
 && ln -sf /usr/bin/7zz /app/bin/7zz && ln -sf /usr/bin/7zz /app/bin/7z && ln -sf /usr/bin/unrar /app/bin/unrar \
 && /opt/tgapi/lib/ld-musl-x86_64.so.1 --library-path /opt/tgapi/lib:/opt/tgapi/usrlib /opt/tgapi/telegram-bot-api --version || true
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
