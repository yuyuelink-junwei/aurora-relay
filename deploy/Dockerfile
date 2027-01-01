# 可选：后端容器镜像（需配合宿主 Mosquitto 与 /etc/aurora 挂载）
FROM python:3.12-slim

WORKDIR /opt/aurora/backend
COPY backend/requirements.txt /opt/aurora/backend/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app /opt/aurora/backend/app
COPY web /opt/aurora/web

ENV AURORA_DATA_DIR=/opt/aurora/data
ENV AURORA_WEB_DIR=/opt/aurora/web
ENV AURORA_MQTT_HOST=127.0.0.1
ENV AURORA_PORT=8000

EXPOSE 8000
VOLUME ["/opt/aurora/data"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
