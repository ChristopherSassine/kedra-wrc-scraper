FROM apache/airflow:2.10.2-python3.11

COPY requirements.txt /tmp/requirements.txt

RUN pip install --no-cache-dir -r /tmp/requirements.txt psycopg2-binary
