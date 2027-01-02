# The web app with its worker in one process, for a host like Render's free plan (docs/hosting-the-demo.md).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

COPY requirements-app.txt .
RUN pip install --no-cache-dir -r requirements-app.txt

COPY . .
# The evaluation cache would write answers to disk. Production refuses to start with it on.
RUN sed -i -E 's/^(  cache_dir:) .*/\1 null/' config.yaml && grep -qx '  cache_dir: null' config.yaml \
 && python -m compileall -q -f app pipeline schema && useradd --no-create-home app

USER app
ENV FAIRTAKE_ENV=prod
CMD ["sh", "-c", "exec python -m app.serve --host 0.0.0.0 --port ${PORT:-10000} --migrate --with-worker"]
