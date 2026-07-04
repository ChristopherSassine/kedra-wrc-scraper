# WRC Scraper Pipeline

This project collects Workplace Relations Commission (WRC) decision records, stores them in a landing zone, transforms them into a cleaner transformed zone, and supports orchestration with Airflow.

## What This Project Does

The pipeline has two main stages:

1. Scrape WRC decision records from the WRC website.
2. Transform the scraped landing data into a cleaner transformed layer.

The project stores:

- metadata in MongoDB
- files in MinIO

The two storage layers are:

- Landing zone: raw downloaded files plus landing metadata
- Transformed zone: cleaned HTML or copied binary files plus transformed metadata

## Architecture

### 1. Scraper

The Scrapy spider is in `wrc_scraper/wrc_scraper/spiders/wrc_decisions.py`.

It:

- requires `start_date` and `end_date`
- opens the WRC advanced search page
- extracts available body filters
- splits the requested range into monthly partitions
- builds WRC search URLs
- crawls result pages
- extracts decision metadata
- downloads each related document/page
- uploads landing files to MinIO
- upserts landing metadata into MongoDB

Important landing behavior:

- HTML files are stored as downloaded using raw `response.body`
- PDF, DOC, and DOCX files are also stored as downloaded
- the landing layer does not clean HTML

This keeps landing data raw and makes the transformation step meaningful.

### 2. Transformation

The transformation script is in `scripts/transform_landing_to_transformed.py`.

It:

- reads successful landing records from MongoDB
- supports optional `--start-date` and `--end-date`
- filters records by `partition_date`
- downloads the related landing files from MinIO
- transforms HTML files with BeautifulSoup
- copies PDF, DOC, and DOCX files as-is
- calculates a new SHA256 hash from transformed bytes
- renames transformed files to `identifier.ext`
- stores transformed files in the transformed MinIO bucket
- upserts transformed metadata into the transformed MongoDB collection

Important transformed HTML behavior:

- removes irrelevant elements such as `script`, `style`, `nav`, `header`, `footer`, `form`, `button`, `iframe`, `svg`, and `noscript`
- removes HTML comments
- prefers `div.content`
- falls back to `main`, then `article`, then `body`, then full soup
- preserves useful HTML structure using `decode_contents()`
- outputs clean HTML, not plain text and not `<pre>`

### 3. Orchestration

Airflow orchestration is defined in `dags/wrc_pipeline_dag.py`.

The DAG contains two tasks:

- `scrape_landing`
- `transform_landing`

Dependency:

- `scrape_landing >> transform_landing`

This means transformation only starts after scraping completes successfully.

## Storage Design

### MongoDB

Collections:

- `LANDING_COLLECTION`
- `TRANSFORMED_COLLECTION`

### MinIO

Buckets:

- `LANDING_BUCKET`
- `TRANSFORMED_BUCKET`

### Object Paths

Landing files are stored under:

- `LANDING_PREFIX/YYYY/MM/file_name`

Transformed files are stored under:

- `TRANSFORMED_PREFIX/YYYY/MM/identifier.ext`

Example:

- `landing/2025/07/adj-00049679.html`
- `transformed/2025/07/ADJ-00049679.html`

## Metadata Strategy

### Landing Metadata

Landing metadata is created by the scraper and includes fields such as:

- `identifier`
- `published_date`
- `description`
- `document_url`
- `body_name`
- `body_id`
- `from_date`
- `to_date`
- `partition_date`
- `file_name`
- `file_type`
- `file_path`
- `file_hash`
- `scrape_status`
- `storage_action`
- `content_changed`

### Transformed Metadata

Transformed metadata is intentionally kept simple and aligned with landing metadata.

The transformation script:

- starts from a copy of the landing metadata
- removes MongoDB `_id`
- updates only the transformed file/status fields

Updated fields in transformed metadata:

- `file_name`
- `file_path`
- `file_hash`
- `storage_action`
- `transform_status`
- `transform_failure_reason`
- `transformed_at`

The script does not add extra metadata like source or derived date fields.

## Idempotency Behavior

The scraper uses `identifier` and `file_hash` to decide whether a landing file is:

- new
- changed
- unchanged

Possible landing `storage_action` values:

- `uploaded_new`
- `uploaded_changed`
- `skipped_unchanged`

The transformation script applies similar logic to transformed records using the transformed file hash.

## Logging

Both the scraper and transformation script use structured JSON logging.

Examples include:

- scraper page and record processing events
- MinIO upload events
- MongoDB save events
- per-record failures
- final run summaries

This makes it easier to inspect behavior in terminal output and Airflow task logs.

## Repository Structure

```text
kedra-wrc-scraper/
├── airflow/
│   └── Dockerfile
├── dags/
│   └── wrc_pipeline_dag.py
├── scripts/
│   └── transform_landing_to_transformed.py
├── wrc_scraper/
│   ├── scrapy.cfg
│   └── wrc_scraper/
│       ├── settings.py
│       ├── storage.py
│       ├── utils.py
│       └── spiders/
│           └── wrc_decisions.py
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

## Important Files

### `wrc_scraper/wrc_scraper/spiders/wrc_decisions.py`

Main spider logic:

- reads date range arguments
- generates partitions
- crawls result pages
- downloads files
- uploads landing documents
- saves landing metadata

### `scripts/transform_landing_to_transformed.py`

Transformation logic:

- reads landing metadata
- downloads landing files
- transforms HTML only
- uploads transformed files
- saves transformed metadata

### `wrc_scraper/wrc_scraper/utils.py`

Shared helpers:

- search URL building
- monthly partition generation
- hashing
- file type detection
- landing object path construction
- JSON log formatting

Note:

- this file still contains an older `clean_html_bytes()` helper, but the current landing flow does not use it

### `wrc_scraper/wrc_scraper/storage.py`

Storage helpers for:

- MinIO uploads
- MongoDB collection access
- metadata lookup by `identifier`
- metadata upsert

### `dags/wrc_pipeline_dag.py`

Airflow DAG that orchestrates:

- scrape to landing
- transform to transformed

### `docker-compose.yml`

Local infrastructure for:

- MongoDB
- MinIO
- Airflow Postgres
- Airflow init
- Airflow webserver
- Airflow scheduler

## Environment Variables

Configuration is driven by `.env`.

Main variables include:

- `MONGO_URI`
- `MONGO_DB`
- `LANDING_COLLECTION`
- `TRANSFORMED_COLLECTION`
- `MINIO_ENDPOINT`
- `MINIO_ACCESS_KEY`
- `MINIO_SECRET_KEY`
- `LANDING_BUCKET`
- `TRANSFORMED_BUCKET`
- `LANDING_PREFIX`
- `TRANSFORMED_PREFIX`
- `WRC_ADVANCED_SEARCH_URL`
- `WRC_ALLOWED_DOMAIN`
- `PARTITION_SIZE`

See `.env.example` for the full list.

## How To Run

### Quick Start

1. Create a local environment file from `.env.example`.
2. Start the local services with Docker Compose.
3. Install the Python dependencies.
4. Run the scraper.
5. Run the transformation script.
6. Optionally run the same flow through Airflow.

### 1. Install Python dependencies

Create `.env` first by copying the values from `.env.example` and adjusting them if needed for your machine.

Example values are already provided for local MongoDB, MinIO, and Airflow usage.

Then install the project dependencies:

```bash
pip install -r requirements.txt
```

### 2. Start infrastructure

```bash
docker compose up -d
```

This starts MongoDB and MinIO, and if you use the current compose file, it also includes the Airflow services.

### 3. Run the scraper manually

From the `wrc_scraper` folder:

```bash
python -m scrapy crawl wrc_decisions -a start_date=01/07/2025 -a end_date=31/07/2025
```

This step:

- fetches WRC decision metadata
- downloads raw document bytes
- uploads landing files to MinIO
- saves landing metadata to MongoDB

### 4. Run the transformation script manually

From the project root:

```bash
python scripts/transform_landing_to_transformed.py --start-date 01/07/2025 --end-date 31/07/2025
```

This step:

- reads successful landing records
- downloads landing files from MinIO
- transforms HTML files and copies binary files as-is
- uploads transformed files to MinIO
- saves transformed metadata to MongoDB

### 5. Verify outputs

After both commands finish, you should be able to see:

- landing metadata in `LANDING_COLLECTION`
- transformed metadata in `TRANSFORMED_COLLECTION`
- landing files in `LANDING_BUCKET`
- transformed files in `TRANSFORMED_BUCKET`

## How To Run With Airflow

Open Airflow at:

- `http://localhost:8080`

Local development login:

- Username: `admin`
- Password: `admin`

These credentials are only for the local Docker demo setup.

Then:

1. Open the `wrc_landing_to_transformed` DAG
2. Trigger a run
3. Optionally pass `start_date` and `end_date`
4. Watch `scrape_landing`
5. Watch `transform_landing`

If both tasks are green, the pipeline completed successfully.

You can verify results in:

- MongoDB collections
- MinIO buckets
- Airflow task logs

The Airflow DAG runs the same two pipeline stages in order:

1. scrape to landing
2. transform landing to transformed

## What Was Implemented In This Project

This repository now includes:

- a Scrapy-based landing ingestion pipeline
- raw landing file storage in MinIO
- landing metadata storage in MongoDB
- a transformation script that cleans only HTML in the transformed layer
- transformed file storage in MinIO
- transformed metadata storage in MongoDB
- idempotent upload/update behavior using `identifier` and `file_hash`
- structured JSON logging
- Docker Compose local infrastructure
- an Airflow DAG for orchestration
