FROM apache/airflow:3.2.1-python3.12@sha256:0956e3ba2053a4bf3e80cc34c08e6ec25779aaf57a50f3e77f216834a4f9c629

COPY airflow/requirements.lock /tmp/eidos-airflow-requirements.lock
RUN pip install --no-cache-dir --no-deps --only-binary=:all: --require-hashes \
      -r /tmp/eidos-airflow-requirements.lock \
    && python -c "from psycopg import __version__, pq; assert __version__ == '3.3.10' and pq.__impl__ == 'binary'"
