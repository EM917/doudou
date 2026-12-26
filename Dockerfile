FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base

FROM base AS daemon
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chmod=755 doudou doudou
ENTRYPOINT ["python", "-m", "doudou.daemon", "/doudou/config.toml"]

FROM base AS runner
COPY --chmod=644 doudou/runner.py /runner.py
ENTRYPOINT ["python", "-I", "/runner.py", "/workspace", "/run/doudou/runner.sock", "/copy", "/run/shell/shell.sock"]

FROM base AS shell
COPY --chmod=644 doudou/shell.py /shell.py
ENTRYPOINT ["python", "-I", "/shell.py", "/workspace", "/run/shell/shell.sock"]

FROM base AS gateway
COPY --chmod=644 doudou/gateway.py /gateway.py
ENTRYPOINT ["python", "-I", "/gateway.py"]
