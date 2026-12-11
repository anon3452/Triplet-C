# Guardian layer (Layer 3): API/dashboard service + Twin Kafka runner.
# One image, two compose services (see root docker-compose.yml):
#   guardian         -> python src/run.py          (API + dashboard on :5000)
#   guardian_runner  -> python src/twin_runner.py  (Kafka twin.sensors -> Guardian API)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app/src
ENV HOST=0.0.0.0
ENV PORT=5000

WORKDIR /app

COPY src/requirements.txt ./src/requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r src/requirements.txt

COPY src/ ./src/

EXPOSE 5000

CMD ["python", "src/run.py"]
