"""
Transformation script for the WRC scraper project.

This script reads successful landing records from MongoDB, downloads their
corresponding files from the landing MinIO bucket, transforms the files where
needed, uploads transformed files to the transformed MinIO bucket, and saves
transformed metadata into MongoDB.

Run example:
    python scripts/transform_landing_to_transformed.py --start-date 01/06/2025 --end-date 31/07/2025
"""

import argparse
import hashlib
import json
import os
from datetime import datetime
from io import BytesIO

import boto3
from bs4 import BeautifulSoup, Comment
from dotenv import load_dotenv
from pymongo import MongoClient


load_dotenv()


def json_log(event, **kwargs):
    """
    Print structured JSON logs.
    """

    log_record = {
        "timestamp": datetime.utcnow().isoformat(),
        "event": event,
        **kwargs,
    }

    print(json.dumps(log_record, ensure_ascii=False))


def calculate_file_hash(file_content):
    """
    Calculate SHA256 hash for file bytes.
    """

    return hashlib.sha256(file_content).hexdigest()


def parse_date_ddmmyyyy(value):
    """
    Convert DD/MM/YYYY string into datetime.
    """

    if not value:
        return None

    return datetime.strptime(value, "%d/%m/%Y")


def get_year_month_from_partition(partition_date):
    """
    Extract year and month from partition_date.
    """

    parsed_date = parse_date_ddmmyyyy(partition_date)
    year = parsed_date.strftime("%Y")
    month = parsed_date.strftime("%m")

    return year, month


def get_content_type(file_type):
    """
    Return correct content type for MinIO upload.
    """

    content_types = {
        "html": "text/html",
        "pdf": "application/pdf",
        "doc": "application/msword",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }

    return content_types.get(file_type, "application/octet-stream")


def get_mongo_client():
    """
    Connect to MongoDB using .env values.
    """

    mongo_uri = os.getenv("MONGO_URI")

    if not mongo_uri:
        raise ValueError("Missing MONGO_URI in .env")

    return MongoClient(mongo_uri)


def get_collections():
    """
    Return landing and transformed MongoDB collections.
    """

    client = get_mongo_client()

    mongo_db = os.getenv("MONGO_DB")
    landing_collection_name = os.getenv("LANDING_COLLECTION")
    transformed_collection_name = os.getenv("TRANSFORMED_COLLECTION")

    if not mongo_db:
        raise ValueError("Missing MONGO_DB in .env")

    if not landing_collection_name:
        raise ValueError("Missing LANDING_COLLECTION in .env")

    if not transformed_collection_name:
        raise ValueError("Missing TRANSFORMED_COLLECTION in .env")

    db = client[mongo_db]

    landing_collection = db[landing_collection_name]
    transformed_collection = db[transformed_collection_name]

    return landing_collection, transformed_collection


def get_minio_client():
    """
    Create MinIO/S3 client using .env values.
    """

    endpoint = os.getenv("MINIO_ENDPOINT")
    access_key = os.getenv("MINIO_ACCESS_KEY")
    secret_key = os.getenv("MINIO_SECRET_KEY")

    if not endpoint:
        raise ValueError("Missing MINIO_ENDPOINT in .env")

    if not access_key:
        raise ValueError("Missing MINIO_ACCESS_KEY in .env")

    if not secret_key:
        raise ValueError("Missing MINIO_SECRET_KEY in .env")

    return boto3.client(
        "s3",
        endpoint_url=f"http://{endpoint}",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
    )


def download_file_from_minio(client, bucket_name, object_path):
    """
    Download file bytes from MinIO.
    """

    response = client.get_object(Bucket=bucket_name, Key=object_path)
    return response["Body"].read()


def upload_file_to_minio(client, bucket_name, object_path, file_content, file_type):
    """
    Upload transformed file bytes to MinIO.
    """

    client.upload_fileobj(
        Fileobj=BytesIO(file_content),
        Bucket=bucket_name,
        Key=object_path,
        ExtraArgs={"ContentType": get_content_type(file_type)},
    )


def transform_html_content(html_bytes):
    """
    Transform HTML file by keeping only the relevant decision content.
    """

    soup = BeautifulSoup(html_bytes, "lxml")

    for tag in soup(
        [
            "script",
            "style",
            "nav",
            "header",
            "footer",
            "form",
            "button",
            "iframe",
            "svg",
            "noscript",
        ]
    ):
        tag.decompose()

    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()

    main_content = soup.select_one("div.content")

    if main_content is None:
        main_content = soup.find("main") or soup.find("article") or soup.body or soup

    cleaned_html = main_content.decode_contents()

    transformed_html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Transformed WRC Decision</title>
</head>
<body>
{cleaned_html}
</body>
</html>
"""

    return transformed_html.encode("utf-8")


def transform_file(file_content, file_type):
    """
    Transform file content based on file type.
    """

    if file_type == "html":
        return transform_html_content(file_content)

    if file_type in ["pdf", "doc", "docx"]:
        return file_content

    return file_content


def build_transformed_object_path(identifier, file_type, partition_date):
    """
    Build MinIO path for transformed file.
    """

    transformed_prefix = os.getenv("TRANSFORMED_PREFIX")

    if not transformed_prefix:
        raise ValueError("Missing TRANSFORMED_PREFIX in .env")

    year, month = get_year_month_from_partition(partition_date)
    file_name = f"{identifier}.{file_type}"
    object_path = f"{transformed_prefix}/{year}/{month}/{file_name}"

    return file_name, object_path


def build_landing_query(start_date=None, end_date=None):
    """
    Build MongoDB query for landing records.
    """

    return {"scrape_status": "success"}


def is_in_partition_date_range(partition_date, start_date=None, end_date=None):
    """
    Check whether partition_date falls within the optional date range.
    """

    if not start_date and not end_date:
        return True

    partition_dt = parse_date_ddmmyyyy(partition_date)

    if start_date:
        start_dt = parse_date_ddmmyyyy(start_date)
        if partition_dt < start_dt:
            return False

    if end_date:
        end_dt = parse_date_ddmmyyyy(end_date)
        if partition_dt > end_dt:
            return False

    return True


def transform_records(start_date=None, end_date=None):
    """
    Main function that transforms landing records into transformed records.
    """

    landing_collection, transformed_collection = get_collections()
    minio_client = get_minio_client()

    landing_bucket = os.getenv("LANDING_BUCKET")
    transformed_bucket = os.getenv("TRANSFORMED_BUCKET")

    if not landing_bucket:
        raise ValueError("Missing LANDING_BUCKET in .env")

    if not transformed_bucket:
        raise ValueError("Missing TRANSFORMED_BUCKET in .env")

    query = build_landing_query(start_date=start_date, end_date=end_date)

    total_landing_records_seen = 0
    total_uploaded_new = 0
    total_uploaded_changed = 0
    total_skipped_unchanged = 0
    total_failed = 0
    failed_records = []

    json_log(
        event="transform_started",
        start_date=start_date,
        end_date=end_date,
        query=query,
    )

    cursor = landing_collection.find(query)

    for landing_record in cursor:
        identifier = landing_record.get("identifier")
        base_metadata = dict(landing_record)
        base_metadata.pop("_id", None)

        try:
            file_path = landing_record.get("file_path")
            file_type = landing_record.get("file_type")
            partition_date = landing_record.get("partition_date")

            if not identifier:
                raise ValueError("Missing identifier")

            if not file_path:
                raise ValueError("Missing file_path")

            if not file_type:
                raise ValueError("Missing file_type")

            if not partition_date:
                raise ValueError("Missing partition_date")

            if not is_in_partition_date_range(
                partition_date=partition_date,
                start_date=start_date,
                end_date=end_date,
            ):
                continue

            total_landing_records_seen += 1

            json_log(
                event="landing_record_processed",
                identifier=identifier,
                file_path=file_path,
                file_type=file_type,
                partition_date=partition_date,
            )

            landing_file_content = download_file_from_minio(
                client=minio_client,
                bucket_name=landing_bucket,
                object_path=file_path,
            )

            transformed_file_content = transform_file(
                file_content=landing_file_content,
                file_type=file_type,
            )

            transformed_file_hash = calculate_file_hash(transformed_file_content)
            transformed_file_name, transformed_file_path = build_transformed_object_path(
                identifier=identifier,
                file_type=file_type,
                partition_date=partition_date,
            )

            existing_transformed = transformed_collection.find_one({"identifier": identifier})

            if (
                existing_transformed
                and (
                    existing_transformed.get("file_hash") == transformed_file_hash
                    or existing_transformed.get("transformed_file_hash") == transformed_file_hash
                )
            ):
                storage_action = "skipped_unchanged"
                total_skipped_unchanged += 1
            else:
                upload_file_to_minio(
                    client=minio_client,
                    bucket_name=transformed_bucket,
                    object_path=transformed_file_path,
                    file_content=transformed_file_content,
                    file_type=file_type,
                )

                if existing_transformed:
                    storage_action = "uploaded_changed"
                    total_uploaded_changed += 1
                else:
                    storage_action = "uploaded_new"
                    total_uploaded_new += 1

                json_log(
                    event="transformed_file_uploaded",
                    identifier=identifier,
                    file_path=transformed_file_path,
                    file_hash=transformed_file_hash,
                    storage_action=storage_action,
                )

            transformed_metadata = dict(base_metadata)
            transformed_metadata.update(
                {
                    "file_name": transformed_file_name,
                    "file_path": transformed_file_path,
                    "file_hash": transformed_file_hash,
                    "storage_action": storage_action,
                    "transform_status": "success",
                    "transform_failure_reason": None,
                    "transformed_at": datetime.utcnow().isoformat(),
                }
            )

            transformed_collection.replace_one(
                {"identifier": identifier},
                transformed_metadata,
                upsert=True,
            )

            json_log(
                event="transformed_record_saved",
                identifier=identifier,
                transform_status="success",
                storage_action=storage_action,
            )

        except Exception as exc:
            total_failed += 1

            failure_reason = f"{type(exc).__name__}: {exc}"
            failed_records.append(
                {
                    "identifier": identifier,
                    "failure_reason": failure_reason,
                }
            )

            failed_metadata = dict(base_metadata)
            failed_metadata.update(
                {
                    "identifier": identifier,
                    "transform_status": "failed",
                    "transform_failure_reason": failure_reason,
                    "transformed_at": datetime.utcnow().isoformat(),
                }
            )

            transformed_collection.replace_one(
                {"identifier": identifier},
                failed_metadata,
                upsert=True,
            )

            json_log(
                event="transform_record_failed",
                identifier=identifier,
                failure_reason=failure_reason,
            )

    json_log(
        event="transform_run_summary",
        total_landing_records_seen=total_landing_records_seen,
        total_uploaded_new=total_uploaded_new,
        total_uploaded_changed=total_uploaded_changed,
        total_skipped_unchanged=total_skipped_unchanged,
        total_failed=total_failed,
        failed_records=failed_records,
    )


def main():
    """ 
    Read optional command-line arguments and run transformation.
    """

    parser = argparse.ArgumentParser(
        description="Transform WRC landing records into transformed records."
    )

    parser.add_argument(
        "--start-date",
        required=False,
        help="Optional start date in DD/MM/YYYY format.",
    )
    parser.add_argument(
        "--end-date",
        required=False,
        help="Optional end date in DD/MM/YYYY format.",
    )

    args = parser.parse_args()

    transform_records(
        start_date=args.start_date,
        end_date=args.end_date,
    )


if __name__ == "__main__":
    main()
