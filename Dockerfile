FROM python:3.12-alpine

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STATE_FILE=/data/state.json

RUN mkdir -p /data

COPY app/ /app/app/

ENTRYPOINT ["python", "-m", "app.main"]
