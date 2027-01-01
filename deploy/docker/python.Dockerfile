# Shared image for the API and all worker entry points (one image, separate processes).
FROM python:3.12.16-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client curl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 qf
WORKDIR /app
COPY requirements/lock.txt requirements/lock.txt
RUN pip install --root-user-action=ignore -r requirements/lock.txt
COPY pyproject.toml ./
COPY packages packages
COPY services services
COPY db db
COPY demo demo
COPY data/ai4i.manifest.json data/ai4i.manifest.json
COPY tests tests
RUN pip install --root-user-action=ignore --no-deps -e . \
 && mkdir -p /data/artifacts && chown -R qf:qf /data
# Pass the git commit (CI does). Empty means: compute a source-tree hash at training time.
ARG QF_CODE_VERSION=""
ENV QF_CODE_VERSION=${QF_CODE_VERSION} QF_ARTIFACT_ROOT=/data/artifacts GIT_PYTHON_REFRESH=quiet
USER qf
EXPOSE 8000
CMD ["uvicorn", "qf_api.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
# One worker: prometheus_client metrics are per process; scale with replicas, not in-process workers.
