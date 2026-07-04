"""Scrapy spider for collecting WRC decision listings, files, and metadata."""

import logging
import os
from pathlib import Path

import scrapy
from dotenv import load_dotenv

from wrc_scraper.utils import (
    extract_body_options,
    build_search_url,
    clean_text,
    generate_monthly_partitions,
    calculate_file_hash,
    get_file_type_from_url,
    build_object_path,
    json_log,
)

from wrc_scraper.storage import (
    upload_bytes_to_minio,
    save_metadata_to_mongo,
    get_metadata_by_identifier,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(PROJECT_ROOT / ".env")


def _require_env(name):
    """Return a required environment variable or raise a clear error."""

    value = os.getenv(name)
    if value is None or value == "":
        raise ValueError(f"Missing required environment variable: {name}")
    return value


class WrcDecisionsSpider(scrapy.Spider):
    """Scrape WRC decision records and persist both files and metadata."""

    name = "wrc_decisions"

    allowed_domains = [_require_env("WRC_ALLOWED_DOMAIN")]

    start_urls = [_require_env("WRC_ADVANCED_SEARCH_URL")]

    def __init__(self, start_date=None, end_date=None, *args, **kwargs):
        """
        Initialize the spider with a required date range.

        Args:
            start_date: Start date passed from the Scrapy command in DD/MM/YYYY format.
            end_date: End date passed from the Scrapy command in DD/MM/YYYY format.
            *args: Extra positional arguments passed by Scrapy.
            **kwargs: Extra keyword arguments passed by Scrapy.

        Returns:
            None.
        """

        super().__init__(*args, **kwargs)
        # Reduce noisy third-party logs so the run output stays focused on
        # this project's structured scraper events.
        logging.getLogger("pymongo").setLevel(logging.WARNING)
        logging.getLogger("botocore").setLevel(logging.WARNING)
        logging.getLogger("boto3").setLevel(logging.WARNING)
        logging.getLogger("s3transfer").setLevel(logging.WARNING)

        if not start_date or not end_date:
            raise ValueError(
                "You must provide start_date and end_date. "
                "Example: scrapy crawl wrc_decisions "
                "-a start_date=01/01/2025 -a end_date=31/03/2025"
            )

        self.start_date = start_date
        self.end_date = end_date

        # Run counters make the final summary easy to compare with the number
        # of records that appeared on the website.
        self.total_records_found = 0
        self.total_successfully_scraped = 0
        self.total_failed = 0
        self.failed_downloads = []

    def parse(self, response):
        """
        Parse the advanced search page and build search-result requests.

        Args:
            response: Scrapy response for the advanced search page.

        Returns:
            Scrapy requests for each body/date search combination.
        """

        # Log the initial page load so each run starts with clear context.
        self.logger.info(
            json_log(
                event="advanced_search_opened",
                url=response.url,
                status=response.status,
                start_date=self.start_date,
                end_date=self.end_date,
            )
        )

        # Read all available body options from the advanced search form.
        body_options = extract_body_options(response)

        self.logger.info(
            json_log(
                event="body_options_detected",
                body_options=body_options,
            )
        )

        # Break the requested date range into monthly windows so the site is
        # queried in smaller, easier-to-track batches.
        date_partitions = generate_monthly_partitions(
            start_date=self.start_date,
            end_date=self.end_date,
        )

        self.logger.info(
            json_log(
                event="date_partitions_generated",
                start_date=self.start_date,
                end_date=self.end_date,
                date_partitions=date_partitions,
            )
        )

        for body_name, body_info in body_options.items():
            body_id = body_info["value"]

            for from_date, to_date in date_partitions:
                # Build one search URL for one body and one date partition.
                search_url = build_search_url(
                    from_date=from_date,
                    to_date=to_date,
                    body_id=body_id,
                )

                self.logger.info(
                    json_log(
                        event="search_url_built",
                        body_name=body_name,
                        body_id=body_id,
                        from_date=from_date,
                        to_date=to_date,
                        partition_date=from_date,
                        search_url=search_url,
                    )
                )

                yield scrapy.Request(
                    url=search_url,
                    callback=self.parse_results,
                    meta={
                        "body_name": body_name,
                        "body_id": body_id,
                        "from_date": from_date,
                        "to_date": to_date,
                        "partition_date": from_date,
                    },
                )

    def parse_results(self, response):
        """
        Parse one filtered search results page.

        Args:
            response: Scrapy response for a WRC search results page.

        Returns:
            Document requests for result cards and failed metadata records for
            cards that do not contain a document URL.
        """

        body_name = response.meta["body_name"]
        body_id = response.meta["body_id"]
        from_date = response.meta["from_date"]
        to_date = response.meta["to_date"]
        partition_date = response.meta["partition_date"]

        # Each result card on the page represents one WRC decision record.
        results = response.css("li.each-item")

        records_found = len(results)
        self.total_records_found += records_found

        # Record how many items this results page contributed to the run.
        self.logger.info(
            json_log(
                event="results_page_processed",
                body_name=body_name,
                body_id=body_id,
                from_date=from_date,
                to_date=to_date,
                partition_date=partition_date,
                results_page=response.url,
                status=response.status,
                records_found=records_found,
            )
        )

        for result in results:
            # Extract the key fields from the result card and normalize text
            # values before they are passed along to document parsing.
            identifier = clean_text(result.css("h2.title a::text").get())
            published_date = clean_text(result.css("span.date::text").get())
            description = clean_text(result.css("p.description::text").get())
            document_link = result.css("a.btn[href*='/en/cases/']::attr(href)").get()

            document_url = response.urljoin(document_link) if document_link else None

            metadata = {
                "identifier": identifier,
                "published_date": published_date,
                "description": description,
                "document_url": document_url,
                "body_name": body_name,
                "body_id": body_id,
                "from_date": from_date,
                "to_date": to_date,
                "partition_date": partition_date,
                "results_page": response.url,
            }

            # Follow the linked document page when a URL is available.
            if document_url:
                yield scrapy.Request(
                    url=document_url,
                    callback=self.parse_document,
                    errback=self.handle_document_error,
                    meta={
                        "metadata": metadata,
                    },
                )
            else:
                # If a result card has no document URL, record it as a failed
                # document so counts and logs still stay complete.
                metadata_record = {
                    **metadata,
                    "document_page_status": None,
                    "final_document_url": None,
                    "file_name": None,
                    "file_type": None,
                    "file_path": None,
                    "file_hash": None,
                    "scrape_status": "failed",
                    "failure_reason": "missing_document_url",
                    "storage_action": None,
                    "content_changed": None,
                }

                self.total_failed += 1

                self.failed_downloads.append(
                    {
                        "identifier": identifier,
                        "document_url": None,
                        "error_code": None,
                        "failure_reason": "missing_document_url",
                    }
                )

                self.logger.warning(
                    json_log(
                        event="missing_document_url",
                        identifier=identifier,
                        body_name=body_name,
                        body_id=body_id,
                        partition_date=partition_date,
                        results_page=response.url,
                        failure_reason="missing_document_url",
                    )
                )

                yield metadata_record

        # Follow pagination until the current body/date partition is exhausted.
        next_page = response.xpath(
            "//a[contains(normalize-space(.), '»')]/@href"
        ).get()

        if next_page:
            next_page_url = response.urljoin(next_page)

            # Log the next page so the crawl path can be reconstructed later.
            self.logger.info(
                json_log(
                    event="pagination_next_page_found",
                    body_name=body_name,
                    body_id=body_id,
                    partition_date=partition_date,
                    current_results_page=response.url,
                    next_page=next_page_url,
                )
            )

            yield response.follow(
                next_page,
                callback=self.parse_results,
                meta=response.meta,
            )
        else:
            # No next page means this search partition has finished.
            self.logger.info(
                json_log(
                    event="pagination_finished",
                    body_name=body_name,
                    body_id=body_id,
                    from_date=from_date,
                    to_date=to_date,
                    partition_date=partition_date,
                    results_page=response.url,
                )
            )

    def parse_document(self, response):
        """
        Parse one decision page or file response and persist its metadata.

        Args:
            response: Scrapy response for the document page or downloaded file.

        Returns:
            A metadata record describing either a successful scrape or a
            document-level failure.
        """

        metadata = response.meta["metadata"]
        identifier = metadata.get("identifier")

        # --------------------------------------------------
        # If the document page did not load successfully, record the failure
        # for this one document and stop processing it.
        # --------------------------------------------------
        if response.status != 200:
            metadata_record = {
                **metadata,
                "document_page_status": response.status,
                "final_document_url": response.url,
                "file_name": None,
                "file_type": None,
                "file_path": None,
                "file_hash": None,
                "scrape_status": "failed",
                "failure_reason": f"http_status_{response.status}",
                "storage_action": None,
                "content_changed": None,
            }

            self.total_failed += 1

            self.failed_downloads.append(
                {
                    "identifier": identifier,
                    "document_url": response.url,
                    "error_code": response.status,
                    "failure_reason": f"http_status_{response.status}",
                }
            )

            self.logger.error(
                json_log(
                    event="document_download_failed",
                    identifier=identifier,
                    body_name=metadata.get("body_name"),
                    body_id=metadata.get("body_id"),
                    partition_date=metadata.get("partition_date"),
                    document_url=response.url,
                    error_code=response.status,
                    failure_reason=f"http_status_{response.status}",
                )
            )

            save_metadata_to_mongo(metadata_record)

            yield metadata_record
            return

        # --------------------------------------------------
        # From here on, the document response itself was successful.
        # --------------------------------------------------
        try:
            # Detect how the file should be handled based on its URL.
            file_type = get_file_type_from_url(response.url)

            # Store landing files exactly as downloaded so the transformed
            # layer can perform any HTML extraction later.
            file_content = response.body

            # Calculate a content hash so we can tell if the document changed.
            file_hash = calculate_file_hash(file_content)

            # Build a predictable file name and MinIO object path.
            file_name, object_path = build_object_path(
                identifier=identifier,
                file_type=file_type,
                partition_date=metadata.get("partition_date"),
            )

            # Check MongoDB first so we can decide whether this document is
            # new, changed, or unchanged.
            existing_metadata = get_metadata_by_identifier(identifier)

            # --------------------------------------------------
            # Case 1: Same identifier exists and content did not change
            # Skip MinIO upload
            # --------------------------------------------------
            if existing_metadata and existing_metadata.get("file_hash") == file_hash:
                metadata_record = {
                    **metadata,
                    "document_page_status": response.status,
                    "final_document_url": response.url,
                    "file_name": existing_metadata.get("file_name", file_name),
                    "file_type": file_type,
                    "file_path": existing_metadata.get("file_path", object_path),
                    "file_hash": file_hash,
                    "scrape_status": "success",
                    "failure_reason": None,
                    "storage_action": "skipped_unchanged",
                    "content_changed": False,
                }

                # Even when the content is unchanged, we still upsert metadata
                # so MongoDB reflects the latest scrape attempt.
                mongo_result = save_metadata_to_mongo(metadata_record)

                self.logger.info(
                    json_log(
                        event="document_skipped_unchanged",
                        identifier=identifier,
                        body_name=metadata.get("body_name"),
                        body_id=metadata.get("body_id"),
                        partition_date=metadata.get("partition_date"),
                        document_url=metadata.get("document_url"),
                        file_path=metadata_record["file_path"],
                        file_type=file_type,
                        file_hash=file_hash,
                        storage_action="skipped_unchanged",
                        content_changed=False,
                        mongo_action=mongo_result["action"],
                        status=response.status,
                    )
                )

                self.total_successfully_scraped += 1

                yield metadata_record
                return

            # --------------------------------------------------
            # Case 2: New document or changed document
            # Upload to MinIO
            # --------------------------------------------------
            # New or changed content should be uploaded to the landing bucket.
            uploaded_path = upload_bytes_to_minio(
                file_content=file_content,
                object_path=object_path,
                file_type=file_type,
            )

            # These flags describe whether MinIO stored a brand new object
            # version or refreshed an existing identifier's content.
            if existing_metadata:
                storage_action = "uploaded_changed"
                content_changed = True
            else:
                storage_action = "uploaded_new"
                content_changed = False

            metadata_record = {
                **metadata,
                "document_page_status": response.status,
                "final_document_url": response.url,
                "file_name": file_name,
                "file_type": file_type,
                "file_path": uploaded_path,
                "file_hash": file_hash,
                "scrape_status": "success",
                "failure_reason": None,
                "storage_action": storage_action,
                "content_changed": content_changed,
            }

            # Upsert the latest metadata after a successful upload.
            mongo_result = save_metadata_to_mongo(metadata_record)

            self.logger.info(
                json_log(
                    event="document_saved",
                    identifier=identifier,
                    body_name=metadata.get("body_name"),
                    body_id=metadata.get("body_id"),
                    partition_date=metadata.get("partition_date"),
                    document_url=metadata.get("document_url"),
                    file_path=uploaded_path,
                    file_type=file_type,
                    file_hash=file_hash,
                    storage_action=storage_action,
                    content_changed=content_changed,
                    mongo_action=mongo_result["action"],
                    status=response.status,
                )
            )

            self.total_successfully_scraped += 1

            yield metadata_record
        except Exception as exc:
            # Catch unexpected per-document errors so a single bad record does
            # not stop the whole spider run.
            failure_reason = f"unexpected_error: {type(exc).__name__}: {exc}"
            metadata_record = {
                **metadata,
                "document_page_status": response.status,
                "final_document_url": response.url,
                "file_name": None,
                "file_type": None,
                "file_path": None,
                "file_hash": None,
                "scrape_status": "failed",
                "failure_reason": failure_reason,
                "storage_action": None,
                "content_changed": None,
            }

            self.total_failed += 1

            self.failed_downloads.append(
                {
                    "identifier": identifier,
                    "document_url": metadata.get("document_url"),
                    "error_code": None,
                    "failure_reason": failure_reason,
                }
            )

            self.logger.error(
                json_log(
                    event="document_processing_failed",
                    identifier=identifier,
                    body_name=metadata.get("body_name"),
                    body_id=metadata.get("body_id"),
                    partition_date=metadata.get("partition_date"),
                    document_url=metadata.get("document_url"),
                    final_document_url=response.url,
                    error_code=None,
                    failure_reason=failure_reason,
                    status=response.status,
                )
            )

            # Try to persist the failed metadata too, so the database still
            # records that this identifier was attempted and failed.
            try:
                save_metadata_to_mongo(metadata_record)
            except Exception as save_exc:
                # If even the failure metadata cannot be saved, log that as a
                # separate event without changing the document result.
                self.logger.error(
                    json_log(
                        event="failed_metadata_save_failed",
                        identifier=identifier,
                        body_name=metadata.get("body_name"),
                        body_id=metadata.get("body_id"),
                        partition_date=metadata.get("partition_date"),
                        document_url=metadata.get("document_url"),
                        final_document_url=response.url,
                        error_code=None,
                        failure_reason=failure_reason,
                        metadata_save_error=(
                            f"{type(save_exc).__name__}: {save_exc}"
                        ),
                        status=response.status,
                    )
                )

            yield metadata_record
            return

    def handle_document_error(self, failure):
        """
        Handle request-level document failures raised by Scrapy.

        Args:
            failure: Twisted failure object for the failed document request.

        Returns:
            A failed metadata record for the affected document.
        """

        request = failure.request
        metadata = request.meta.get("metadata", {})

        identifier = metadata.get("identifier")
        failure_reason = failure.getErrorMessage()

        # Build a failed metadata record when Scrapy cannot fetch the document
        # at all, such as timeouts or connection errors.
        metadata_record = {
            **metadata,
            "document_page_status": None,
            "final_document_url": request.url,
            "file_name": None,
            "file_type": None,
            "file_path": None,
            "file_hash": None,
            "scrape_status": "failed",
            "failure_reason": failure_reason,
            "storage_action": None,
            "content_changed": None,
        }

        self.total_failed += 1

        self.failed_downloads.append(
            {
                "identifier": identifier,
                "document_url": request.url,
                "error_code": None,
                "failure_reason": failure_reason,
            }
        )

        self.logger.error(
            json_log(
                event="document_request_failed",
                identifier=identifier,
                body_name=metadata.get("body_name"),
                body_id=metadata.get("body_id"),
                partition_date=metadata.get("partition_date"),
                document_url=request.url,
                error_code=None,
                failure_reason=failure_reason,
            )
        )

        # Save the failure so MongoDB stays aligned with the scraper summary.
        save_metadata_to_mongo(metadata_record)

        yield metadata_record

    def closed(self, reason):
        """
        Log the final run summary when the spider finishes.

        Args:
            reason: Scrapy close reason string.

        Returns:
            None.
        """

        # Emit one summary event so it is easy to compare found, successful,
        # and failed records for the full run.
        self.logger.info(
            json_log(
                event="run_summary",
                reason=reason,
                start_date=self.start_date,
                end_date=self.end_date,
                total_records_found=self.total_records_found,
                total_successfully_scraped=self.total_successfully_scraped,
                total_failed=self.total_failed,
                failed_downloads=self.failed_downloads,
            )
        )
