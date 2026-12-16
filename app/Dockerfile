# aiops demo app: stdlib-only Python, no pip install, no third-party code in the image.
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080 \
    APP_VERSION=dev

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY server.py /app/server.py

USER 10001:10001
EXPOSE 8080

# Docker/local only; ECS ignores this. The task definition carries its own healthCheck.
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2); sys.exit(0)"]

# Exec form: python is PID 1 and receives SIGTERM from ECS directly.
STOPSIGNAL SIGTERM
CMD ["python", "/app/server.py"]
