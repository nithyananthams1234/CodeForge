
FROM python:3.12-slim

WORKDIR /workspace

RUN apt-get update \
    && apt-get install -y --no-install-recommends less \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pytest

CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
