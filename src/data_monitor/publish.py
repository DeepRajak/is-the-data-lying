"""Put the page and its data together, and upload them if there is somewhere to upload to."""

import json
import shutil
from pathlib import Path, PurePosixPath
from typing import NoReturn
from uuid import uuid4

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from data_monitor.config import BUILD_DIR, ROOT, MonitorError
from data_monitor.subscribe import FEED_FILE, live_files

STATUS_SCHEMA_PATH = ROOT / "schemas" / "status.schema.json"
STATUS_FILE = "data/status.json"

# The site tells browsers not to guess file types, so a wrong type here breaks the page. Python's
# own lookup (mimetypes) is no use: it reads the Windows registry, so its answers vary by computer.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".ico": "image/x-icon",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
    ".xml": "application/atom+xml; charset=utf-8",
}

# How many seconds browsers and CloudFront may keep a copy before they ask again.
DATA_MAX_AGE = 60
PAGE_MAX_AGE = 300


class PublishError(MonitorError):
    """The page could not be checked, assembled or uploaded."""


def publish_site(
    status_path: Path,
    site_dir: Path,
    out_dir: Path,
    site_bucket: str | None,
    distribution_id: str | None,
) -> None:
    """Assemble the page in out_dir. If there is a bucket, upload it as well.

    Both inputs are checked before anything is changed, here or online.
    """
    files = read_page(site_dir)
    files[STATUS_FILE] = read_status(status_path)  # replaces any sample kept with the page
    files |= live_files(json.loads(files[STATUS_FILE]))

    clear(out_dir)
    for name, content in files.items():
        path = out_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    print(f"Assembled {len(files)} files in {out_dir}")

    if not site_bucket:
        return
    try:
        upload(files, site_bucket)
        if distribution_id:
            refresh_data(distribution_id)
    except (BotoCoreError, ClientError) as error:
        raise PublishError(f"Publishing to {site_bucket} failed: {error}") from error


def read_status(path: Path) -> bytes:
    """The content of status.json, or an error if the page could not rely on it."""
    if not path.is_file():
        raise PublishError(f"{path} does not exist. Run 'data-monitor export' first.")
    content = path.read_bytes()
    try:
        status = json.loads(content.decode("utf-8"), parse_constant=refuse_constant)
    except ValueError as error:
        raise PublishError(f"{path} is not valid JSON: {error}") from error

    schema = json.loads(STATUS_SCHEMA_PATH.read_text(encoding="utf-8"))
    problem = best_match(Draft202012Validator(schema).iter_errors(status))
    if problem:
        raise PublishError(f"{path} breaks its schema at {problem.json_path}: {problem.message}")
    return content


def refuse_constant(name: str) -> NoReturn:
    """Python reads and writes NaN and Infinity in JSON, but browsers reject the whole file."""
    raise ValueError(f"{name} is not allowed")


def read_page(site_dir: Path) -> dict[str, bytes]:
    """The page's own files, by their path on the website."""
    files = {}
    for path in sorted(site_dir.rglob("*")):
        name = path.relative_to(site_dir).as_posix()
        if path.is_dir() or any(part.startswith(".") for part in PurePosixPath(name).parts):
            continue  # hidden files are leftovers of editors and file managers
        if path.suffix not in CONTENT_TYPES:
            raise PublishError(f"No content type is set for {name}. Add it in publish.py.")
        files[name] = path.read_bytes()
    if "index.html" not in files:
        raise PublishError(f"There is no index.html in {site_dir}.")
    return files


def clear(out_dir: Path) -> None:
    """Start with an empty folder, so a file that has left the page does not linger."""
    # Deleting is only allowed inside build/. A wrong path must never cost anyone their files.
    folder = out_dir.resolve()
    if BUILD_DIR.resolve() not in folder.parents:
        raise PublishError(f"Refusing to clear {out_dir}, because it is not inside {BUILD_DIR}.")
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)


def upload(files: dict[str, bytes], bucket: str) -> None:
    """Upload every file. Files that have left the page are not deleted from the bucket."""
    s3 = boto3.client("s3")
    for name in sorted(files, key=upload_order):
        max_age = DATA_MAX_AGE if is_live(name) else PAGE_MAX_AGE
        s3.put_object(
            Bucket=bucket,
            Key=name,
            Body=files[name],
            ContentType=CONTENT_TYPES[PurePosixPath(name).suffix],
            CacheControl=f"public, max-age={max_age}",
        )
    print(f"Uploaded {len(files)} files to s3://{bucket}")


def is_live(name: str) -> bool:
    """Whether a file changes with the results, every hour."""
    return name in (STATUS_FILE, FEED_FILE) or name.startswith("badges/")


def upload_order(name: str) -> tuple[bool, bool, str]:
    """Scripts and styles, then the page that uses them, then the data.

    If an upload stops halfway, nothing online refers to a file that is not there yet.
    """
    return is_live(name), name.endswith(".html"), name


def refresh_data(distribution_id: str) -> None:
    """Make CloudFront fetch the new data now, not when its copy is a minute old.

    Only the data changes every hour. Copies of the page's own files expire after five minutes, so
    a change to them needs no help. Naming all of them here as well, every hour, would use up the
    1,000 paths a month that are free.
    """
    boto3.client("cloudfront").create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={
            "Paths": {"Quantity": 1, "Items": [f"/{STATUS_FILE}"]},
            "CallerReference": str(uuid4()),  # must be new every time, or CloudFront ignores it
        },
    )
    print(f"Asked CloudFront to refresh {STATUS_FILE}")
