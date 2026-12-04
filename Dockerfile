FROM python:3.12-slim

# 演练台为单房间内存状态：gunicorn 固定 1 worker + 多线程。
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# 先装依赖，利用 Docker 层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 拷贝应用
COPY . .

EXPOSE 8000

HEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=12 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2).status==200 else 1)"

# 单 worker 保证 DrillEngine 内存状态一致；gthread 支撑并发控制请求。
CMD ["gunicorn", "--worker-class", "gthread", "--workers", "1", \
     "--threads", "8", "--bind", "0.0.0.0:8000", \
     "--access-logfile", "-", "--error-logfile", "-", "app:app"]
