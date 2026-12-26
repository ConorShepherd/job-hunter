FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY static ./static
RUN useradd --system --no-create-home app
USER app
ENV PORT=8080 PYTHONUNBUFFERED=1
# One worker: rate limits are kept in memory. No access log: it would record visitors' addresses.
CMD ["sh", "-c", "exec uvicorn web_app:app --host 0.0.0.0 --port $PORT --workers 1 --no-access-log"]
