FROM python:3.14.2-slim@sha256:1a3c6dbfd2173971abba880c3cc2ec4643690901f6ad6742d0827bae6cefc925

WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY __init__.py cli.py release.py store.py ./kafka_synthetic/
COPY fixtures ./kafka_synthetic/fixtures
ENV PYTHONPATH=/app
ENTRYPOINT ["python", "-m", "kafka_synthetic.cli"]
