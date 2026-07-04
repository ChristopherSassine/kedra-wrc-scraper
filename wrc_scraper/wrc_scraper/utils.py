"""Utility helpers for building search URLs, cleaning content, and formatting logs."""

from calendar import monthrange
from datetime import datetime
import hashlib
import html
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode, urlparse

from bs4 import BeautifulSoup, Comment
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def _require_env(name):
    """Return a required environment variable or raise a clear error."""

    value = os.getenv(name)
    if value is None:
        raise ValueError(f"Missing required environment variable: {name}")
    return value

def extract_body_options(response):
    """
    Extract Body checkbox options from the WRC advanced search page.

    Args:
        response: Scrapy response for the WRC advanced search page.

    Returns:
        A dictionary keyed by body label, where each value contains the
        checkbox id, form field name, and submitted value.
    """

    body_options = {}

    # Read each body checkbox so the spider can later build one search per body.
    for checkbox in response.css("input[type='checkbox'][id^='CB2_']"):
        checkbox_id = checkbox.css("::attr(id)").get()
        checkbox_name = checkbox.css("::attr(name)").get()
        checkbox_value = checkbox.css("::attr(value)").get()
        label_text = response.css(f"label[for='{checkbox_id}']::text").get()

        # Only keep options that have readable label text.
        if label_text:
            body_options[label_text.strip()] = {
                "id": checkbox_id,
                "field": checkbox_name,
                "value": checkbox_value,
            }

    return body_options


def build_search_url(from_date, to_date, body_id):
    """
    Build the WRC search results URL for one body and one date range.

    Args:
        from_date: Start date string in DD/MM/YYYY format.
        to_date: End date string in DD/MM/YYYY format.
        body_id: Body value expected by the WRC search form.

    Returns:
        A full search URL string.
    """

    advanced_search_url = _require_env("WRC_ADVANCED_SEARCH_URL")
    parsed_search_url = urlparse(advanced_search_url)
    base_url = (
        f"{parsed_search_url.scheme}://"
        f"{parsed_search_url.netloc}"
        f"{parsed_search_url.path}"
    )

    # These parameters mirror the advanced search form used on the website.
    query_params = {
        "decisions": _require_env("WRC_SEARCH_DECISIONS"),
        "from": from_date,
        "to": to_date,
        "legislationsub": _require_env("WRC_LEGISLATION_SUB"),
        "body": body_id,
    }

    return f"{base_url}?{urlencode(query_params)}"


def clean_text(value):
    """
    Clean scraped text by removing extra spaces, tabs, and line breaks.

    Args:
        value: Raw scraped text, or None.

    Returns:
        A cleaned string, or None if the input is empty.
    """

    if value is None:
        return None

    # Collapse repeated whitespace into single spaces to keep fields consistent.
    cleaned = " ".join(value.split())

    return cleaned if cleaned else None


def generate_monthly_partitions(start_date, end_date):
    """
    Generate monthly date partitions between start_date and end_date.

    Args:
        start_date: Start date string in DD/MM/YYYY format.
        end_date: End date string in DD/MM/YYYY format.

    Returns:
        A list of (from_date, to_date) tuples covering the range month by month.
    """

    partition_size = _require_env("PARTITION_SIZE")

    if partition_size != "monthly":
        raise ValueError(
            "Unsupported PARTITION_SIZE. Only 'monthly' is currently supported."
        )

    start = datetime.strptime(start_date, "%d/%m/%Y")
    end = datetime.strptime(end_date, "%d/%m/%Y")

    if start > end:
        raise ValueError("start_date cannot be after end_date")

    partitions = []

    current_start = start

    # Break the requested date range into monthly windows for smaller searches.
    while current_start <= end:
        last_day_of_month = monthrange(current_start.year, current_start.month)[1]

        current_end = datetime(
            current_start.year,
            current_start.month,
            last_day_of_month,
        )

        if current_end > end:
            current_end = end

        # Store each window in the same date format the website expects.
        partitions.append(
            (
                current_start.strftime("%d/%m/%Y"),
                current_end.strftime("%d/%m/%Y"),
            )
        )

        # Move to the first day of the next month.
        if current_start.month == 12:
            current_start = datetime(current_start.year + 1, 1, 1)
        else:
            current_start = datetime(current_start.year, current_start.month + 1, 1)

    return partitions


def calculate_file_hash(content):
    """
    Calculate SHA-256 hash for downloaded file/page content.

    Args:
        content: Downloaded file or page bytes.

    Returns:
        A SHA-256 hex digest string.
    """

    # The hash is used to detect whether a document changed between runs.
    return hashlib.sha256(content).hexdigest()


def get_file_type_from_url(url):
    """
    Detect file type from the URL extension.

    Args:
        url: Final document URL.

    Returns:
        A file type string such as "pdf", "docx", "doc", "html", or "unknown".
    """

    path = urlparse(url).path.lower()

    if path.endswith(".pdf"):
        return "pdf"

    if path.endswith(".docx"):
        return "docx"

    if path.endswith(".doc"):
        return "doc"

    if path.endswith(".html") or path.endswith(".htm"):
        return "html"

    return "unknown"



def safe_filename(value):
    """
    Convert an identifier into a safe filename.

    Args:
        value: Raw identifier string.

    Returns:
        A lowercase filename-safe string.
    """

    if value is None:
        return "unknown"

    value = value.lower().strip()

    # Replace anything that is not a letter or number with a dash.
    value = re.sub(r"[^a-z0-9]+", "-", value)

    # Remove dashes from the beginning and end.
    value = value.strip("-")

    return value or "unknown"




def build_object_path(identifier, file_type, partition_date):
    """
    Build the object path used inside the MinIO landing bucket.

    Args:
        identifier: WRC decision identifier.
        file_type: File type string such as html or pdf.
        partition_date: Partition start date in DD/MM/YYYY format.

    Returns:
        A tuple of (file_name, object_path).
    """

    partition = datetime.strptime(partition_date, "%d/%m/%Y")

    year = partition.strftime("%Y")
    month = partition.strftime("%m")

    # Group files by year and month so the landing bucket stays organized.
    file_name = f"{safe_filename(identifier)}.{file_type}"

    landing_prefix = _require_env("LANDING_PREFIX").strip("/")
    if not landing_prefix:
        raise ValueError("LANDING_PREFIX cannot be empty")
    object_path = f"{landing_prefix}/{year}/{month}/{file_name}"

    return file_name, object_path


def clean_html_bytes(html_bytes):
    """
    Create stable HTML content for WRC HTML decision pages.

    Args:
        html_bytes: Raw HTML bytes downloaded from the site.

    Returns:
        Cleaned HTML bytes containing stable decision content.
    """

    soup = BeautifulSoup(html_bytes, "lxml")

    # Remove obvious page chrome so the cleaned file focuses on the decision.
    for tag in soup(["script", "style", "noscript", "iframe", "svg", "form", "nav", "header", "footer"]):
        tag.decompose()

    # Remove HTML comments because they are not part of the document itself.
    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()

    # On WRC pages, the main decision text usually lives inside div.content.
    main_content = soup.select_one("div.content")

    # Fall back to other common content containers if div.content is missing.
    if main_content is None:
        main_content = soup.find("main") or soup.find("article") or soup.body or soup

    # Normalize the visible text so small HTML layout changes do not matter.
    text = main_content.get_text(separator="\n")

    lines = []
    for line in text.splitlines():
        line = " ".join(line.split())
        if line:
            lines.append(line)

    # Wrap the cleaned text in a minimal HTML shell for consistent storage.
    stable_text = "\n".join(lines)
    escaped_text = html.escape(stable_text)

    stable_html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
</head>
<body>
<pre>{escaped_text}</pre>
</body>
</html>
"""

    return stable_html.encode("utf-8")


def json_log(event, **kwargs):
    """
    Create a structured JSON log message.

    Args:
        event: Short event name.
        kwargs: Extra fields to include in the log record.

    Returns:
        A JSON string ready for the logger.
    """

    # Structured JSON logs make it easier to trace what happened per record.
    log_record = {
        "timestamp": datetime.utcnow().isoformat(),
        "event": event,
        **kwargs,
    }

    return json.dumps(log_record, ensure_ascii=False)
