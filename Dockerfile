FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com -r requirements.txt
COPY app ./app
COPY backend ./backend
COPY web ./web
COPY data/items.json ./data/items.json
COPY data/raw ./data/raw
COPY models/cn_clip_vision.fp16.onnx ./models/cn_clip_vision.fp16.onnx
ENV DATA_DIR=/data
ENV SHIXING_VISION_MODEL=/app/models/cn_clip_vision.fp16.onnx
EXPOSE 8765
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8765"]
