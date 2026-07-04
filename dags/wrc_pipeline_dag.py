from datetime import datetime

from airflow import DAG
from airflow.operators.bash import BashOperator


default_args = {
    "owner": "kedra",
}


with DAG(
    dag_id="wrc_landing_to_transformed",
    default_args=default_args,
    description="Scrape WRC decisions into landing storage, then transform them.",
    start_date=datetime(2025, 1, 1),
    schedule=None,
    catchup=False,
    params={
        "start_date": "01/07/2025",
        "end_date": "31/07/2025",
    },
) as dag:
    scrape_landing = BashOperator(
        task_id="scrape_landing",
        bash_command=(
            "cd /opt/airflow/workspace/wrc_scraper && "
            "python -m scrapy crawl wrc_decisions "
            "-a start_date='{{ dag_run.conf.get(\"start_date\", params.start_date) }}' "
            "-a end_date='{{ dag_run.conf.get(\"end_date\", params.end_date) }}'"
        ),
    )

    transform_landing = BashOperator(
        task_id="transform_landing",
        bash_command=(
            "cd /opt/airflow/workspace && "
            "python scripts/transform_landing_to_transformed.py "
            "--start-date '{{ dag_run.conf.get(\"start_date\", params.start_date) }}' "
            "--end-date '{{ dag_run.conf.get(\"end_date\", params.end_date) }}'"
        ),
    )

    scrape_landing >> transform_landing
