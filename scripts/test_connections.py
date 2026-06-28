import os
from pathlib import Path

import boto3
from dotenv import load_dotenv
from pymongo import MongoClient


# Find project root: scripts/.. = main project folder
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Load .env from the main project folder
load_dotenv(PROJECT_ROOT / ".env")


# -----------------------------
# Test MongoDB connection
# -----------------------------
mongo_uri = os.getenv("MONGO_URI")
mongo_db_name = os.getenv("MONGO_DB")

if not mongo_uri:
    raise ValueError("MONGO_URI is missing from .env")

if not mongo_db_name:
    raise ValueError("MONGO_DB is missing from .env")

mongo_client = MongoClient(mongo_uri)
db = mongo_client[mongo_db_name]

db.test_collection.insert_one({"message": "MongoDB connection works"})
print("MongoDB connection works")


# -----------------------------
# Test MinIO connection
# -----------------------------
minio_endpoint = os.getenv("MINIO_ENDPOINT")
minio_access_key = os.getenv("MINIO_ACCESS_KEY")
minio_secret_key = os.getenv("MINIO_SECRET_KEY")
landing_bucket = os.getenv("LANDING_BUCKET")
transformed_bucket = os.getenv("TRANSFORMED_BUCKET")

required_vars = {
    "MINIO_ENDPOINT": minio_endpoint,
    "MINIO_ACCESS_KEY": minio_access_key,
    "MINIO_SECRET_KEY": minio_secret_key,
    "LANDING_BUCKET": landing_bucket,
    "TRANSFORMED_BUCKET": transformed_bucket,
}

for key, value in required_vars.items():
    if not value:
        raise ValueError(f"{key} is missing from .env")

s3_client = boto3.client(
    "s3",
    endpoint_url=f"http://{minio_endpoint}",
    aws_access_key_id=minio_access_key,
    aws_secret_access_key=minio_secret_key,
)

buckets = [bucket["Name"] for bucket in s3_client.list_buckets()["Buckets"]]

print("Existing MinIO buckets:", buckets)

if landing_bucket not in buckets:
    s3_client.create_bucket(Bucket=landing_bucket)
    print(f"Created bucket: {landing_bucket}")

if transformed_bucket not in buckets:
    s3_client.create_bucket(Bucket=transformed_bucket)
    print(f"Created bucket: {transformed_bucket}")

print("MinIO connection works")