# One image for all four services; SERVICE_MODULE picks which one runs.
FROM python:3.14-slim
WORKDIR /app
COPY services/requirements.txt services/requirements.txt
RUN pip install --no-cache-dir -r services/requirements.txt
COPY services services
COPY data data
COPY policies policies
RUN useradd --create-home app
USER app
CMD exec uvicorn "$SERVICE_MODULE" --host 0.0.0.0 --port "${PORT:-8080}"
