FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    ARCHIV_INBOX=/app/web_nahledy \
    ARCHIV_VYSTUP=/app/hotovo \
    AUTH_MODE=none \
    GCS_SYNC_IMAGES=lazy

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . ./

RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/hotovo /app/web_nahledy \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

CMD ["sh", "-c", "exec python prohlizec.py --web --host 0.0.0.0 --port \"${PORT:-8080}\" --inbox \"${ARCHIV_INBOX:-/app/web_nahledy}\" --vystup \"${ARCHIV_VYSTUP:-/app/hotovo}\" --neotvirej"]
