FROM python:3.12-alpine
WORKDIR /app
COPY sync.py /app/sync.py
ENV DATA_DIR=/data TZ=Europe/Berlin PYTHONUNBUFFERED=1
VOLUME ["/data", "/keys"]
ENTRYPOINT ["python3", "/app/sync.py"]
