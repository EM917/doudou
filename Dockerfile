FROM python:3.13-slim AS daemon
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY doudou doudou
ENTRYPOINT ["python", "-m", "doudou.daemon", "/doudou/config.toml"]

FROM python:3.13-slim AS runner
COPY doudou/runner.py /runner.py
ENTRYPOINT ["python", "-I", "/runner.py", "/workspace", "/run/doudou/runner.sock"]
