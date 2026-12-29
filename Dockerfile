FROM denoland/deno:bin AS deno

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libopus0 && rm -rf /var/lib/apt/lists/*
COPY --from=deno /deno /usr/local/bin/deno
WORKDIR /app
COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt
COPY . .
ENV CLOUD_MODE=1 BOT_PROFILE=ellen PYTHONUNBUFFERED=1 PYTHONUTF8=1
CMD ["python", "main.py"]
