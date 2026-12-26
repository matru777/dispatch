FROM python:3.12.16-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/dispatch

COPY requirements.txt requirements-kafka.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --only-binary=:all: -r requirements.txt -r requirements-kafka.txt && pip check

RUN groupadd --system dispatch && useradd --system --gid dispatch --no-create-home dispatch
COPY app/ app/
COPY database/ database/
USER dispatch
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
