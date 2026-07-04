"""Storage helpers for MinIO uploads and MongoDB metadata persistence."""

import os
from io import BytesIO

import boto3
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv()


def get_minio_client():
    """
    Create and return a MinIO client.

    Args:
        None.

    Returns:
        A boto3 client configured for the MinIO endpoint.
    """

    # MinIO speaks an S3-compatible API, so boto3 can be used to connect.
    endpoint = os.getenv("MINIO_ENDPOINT")
    access_key = os.getenv("MINIO_ACCESS_KEY")
    secret_key = os.getenv("MINIO_SECRET_KEY")

    return boto3.client(
        "s3",
        endpoint_url=f"http://{endpoint}",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
    )


def get_content_type(file_type):
    """
    Return the correct content type based on file type.

    Args:
        file_type: File type label such as html, pdf, doc, or docx.

    Returns:
        A MIME type string for upload.
    """

    content_types = {
        "html": "text/html",
        "pdf": "application/pdf",
        "doc": "application/msword",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }

    return content_types.get(file_type, "application/octet-stream")


def upload_bytes_to_minio(file_content, object_path, file_type):
    """
    Upload downloaded file/page bytes to the landing MinIO bucket.

    Args:
        file_content: Raw bytes to upload.
        object_path: Path where the file will be stored in the bucket.
        file_type: File type label such as html, pdf, doc, docx, or unknown.

    Returns:
        The uploaded object path.
    """

    bucket_name = os.getenv("LANDING_BUCKET")

    # Create the client only when a document needs to be uploaded.
    client = get_minio_client()

    # Upload the in-memory bytes and tag the object with its content type.
    client.upload_fileobj(
        Fileobj=BytesIO(file_content),
        Bucket=bucket_name,
        Key=object_path,
        ExtraArgs={
            "ContentType": get_content_type(file_type),
        },
    )

    return object_path


def get_mongo_collection():
    """
    Connect to MongoDB and return the landing metadata collection.

    Args:
        None.

    Returns:
        The MongoDB collection used for landing metadata.
    """

    mongo_uri = os.getenv("MONGO_URI")
    mongo_db = os.getenv("MONGO_DB")
    collection_name = os.getenv("LANDING_COLLECTION")

    # Environment variables keep database details outside the codebase.
    client = MongoClient(mongo_uri)
    db = client[mongo_db]

    return db[collection_name]


def get_metadata_by_identifier(identifier):
    """
    Find an existing MongoDB metadata record by WRC identifier.

    Args:
        identifier: WRC decision identifier.

    Returns:
        The matching MongoDB document, or None if it does not exist.
    """

    if not identifier:
        return None

    # This lookup supports idempotency by checking whether the identifier
    # has already been stored in MongoDB.
    collection = get_mongo_collection()

    return collection.find_one({"identifier": identifier})




def save_metadata_to_mongo(metadata):
    """
    Save one metadata record to MongoDB in an idempotent way.

    Args:
        metadata: Metadata dictionary for one scraped document.

    Returns:
        A dictionary describing whether MongoDB inserted or updated the record.
    """

    collection = get_mongo_collection()

    identifier = metadata.get("identifier")

    if not identifier:
        raise ValueError("Cannot save metadata without identifier")

    # Use one upsert operation so new records are inserted and existing ones
    # are updated without separate branching logic.
    result = collection.update_one(
        {"identifier": identifier},
        {"$set": metadata},
        upsert=True,
    )

    # When upserted_id is present, MongoDB created a brand new document.
    if result.upserted_id:
        return {
            "action": "inserted",
            "mongo_id": result.upserted_id,
        }

    # Otherwise the identifier already existed and the record was updated.
    return {
        "action": "updated",
        "mongo_id": None,
    }
