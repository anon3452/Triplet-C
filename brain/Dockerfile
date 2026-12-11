FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt /tmp/brain-requirements.txt
RUN pip install --no-cache-dir -r /tmp/brain-requirements.txt

COPY run_brain.py ./brain/
COPY src/ ./brain/src/
COPY config/ ./brain/config/
COPY mocks/ ./brain/mocks/
COPY axes/emergency/agent/ ./brain/axes/emergency/agent/
COPY axes/energy/agent/ ./brain/axes/energy/agent/
COPY axes/pollution/agent/ ./brain/axes/pollution/agent/
COPY axes/transportation/agent/ ./brain/axes/transportation/agent/

CMD ["python", "brain/run_brain.py", "--source", "live"]
