FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements-render.txt ./
RUN pip install --upgrade pip && pip install -r requirements-render.txt

COPY core ./core
COPY agent ./agent
COPY plugins ./plugins
COPY functions ./functions
COPY app ./app
COPY db ./db

EXPOSE 10000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000}"]
