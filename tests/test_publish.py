"""Publishing: what may go online, in which order, and what must never be deleted."""

import json
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from data_monitor import publish
from data_monitor.config import SITE_DIR
from data_monitor.publish import PublishError, publish_site

BUCKET = "example-site"


def valid_status() -> dict:
    feed = {
        "id": "usgs",
        "name": "USGS earthquakes",
        "description": "Earthquakes – worldwide",  # not plain ASCII, so encoding mistakes show
        "homepage": "https://earthquake.usgs.gov/",
        "unit": "earthquakes in 24 hours",
        "status": "healthy",
        "summary": "Nothing is wrong.",
        "last_hour": "2026-12-31T06:00:00Z",
        "last_checked_at": "2026-12-31T06:17:00Z",
        "valid_until": "2026-12-31T11:00:00Z",
        "record_count": 250,
        "baseline_count": 260.5,
        "baseline_note": "Median of the samples.",
        "volume_ratio": 0.96,
        "checks": [],
        "history": [],
    }
    return {
        "schema_version": 1,
        "generated_at": "2026-12-31T06:17:00Z",
        "stale_after": "2026-12-31T09:17:00Z",
        "history_days": 14,
        "totals": {"healthy": 1, "suspicious": 0, "broken": 0, "unknown": 0},
        "feeds": [feed],
        "incidents": [],
        "archive_history": [],
        "archive_capture": None,
        "fault_test": None,
    }


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def contents(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


class Project:
    """A small project folder: a page and the status.json of a good run."""

    def __init__(self, root: Path) -> None:
        self.site = root / "site"
        self.status = root / "build" / "status.json"
        self.out = root / "build" / "site"
        write(self.site / "index.html", "<title>Page</title>")
        write(self.site / "app.js", "// script")
        write(self.site / "styles.css", "/* style */")
        write(self.status, json.dumps(valid_status(), ensure_ascii=False))

    def publish(self, bucket: str | None = None, distribution: str | None = None) -> None:
        publish_site(self.status, self.site, self.out, bucket, distribution)


@pytest.fixture
def project(tmp_path, monkeypatch) -> Project:
    monkeypatch.setattr(publish, "BUILD_DIR", tmp_path / "build")
    return Project(tmp_path)


@pytest.fixture
def aws(monkeypatch):
    """A pretend AWS. The made-up keys make sure no test can reach a real account."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET)
        yield


def uploaded() -> dict[str, dict]:
    """What is in the bucket, with the headers visitors would get."""
    s3 = boto3.client("s3")
    names = [item["Key"] for item in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    return {name: s3.get_object(Bucket=BUCKET, Key=name) for name in names}


class RecordingAws:
    """Stands in for both AWS clients. Writes down each call, and can fail on one file."""

    def __init__(self, monkeypatch, fail_on: str | None = None) -> None:
        self.calls: list[str] = []
        self.fail_on = fail_on
        monkeypatch.setattr(publish.boto3, "client", lambda service: self)

    def put_object(self, *, Key: str, **_) -> None:
        if Key == self.fail_on:
            raise ClientError({"Error": {"Code": "SlowDown", "Message": "Later"}}, "PutObject")
        self.calls.append(Key)

    def create_invalidation(self, *, InvalidationBatch: dict, **_) -> None:
        self.calls += [f"refresh {path}" for path in InvalidationBatch["Paths"]["Items"]]


# ---------- Assembling ----------


def test_without_a_bucket_it_only_assembles_a_fresh_copy(project, monkeypatch):
    aws = RecordingAws(monkeypatch)
    write(project.out / "old.html", "left by an earlier run")
    write(project.site / ".DS_Store", "left by a file manager")
    write(project.site / "data" / "status.json", "a sample, not the real results")

    project.publish(distribution="E123")

    made = contents(project.out)
    assert {"feed.xml", "badges/usgs.svg"} <= made.keys()  # test_subscribe.py looks inside
    assert {
        name: made[name] for name in made if name.endswith((".html", ".js", ".css", ".json"))
    } == {
        "index.html": b"<title>Page</title>",
        "app.js": b"// script",
        "styles.css": b"/* style */",
        "data/status.json": project.status.read_bytes(),
    }
    assert aws.calls == []


@pytest.mark.parametrize("folder", ["site", "documents", "build", "build/../documents"])
def test_it_never_clears_a_folder_outside_build(project, tmp_path, folder):
    write(tmp_path / folder / "keep.txt", "precious")
    project.out = tmp_path / folder

    with pytest.raises(PublishError, match="Refusing to clear"):
        project.publish()

    assert (tmp_path / folder / "keep.txt").read_text(encoding="utf-8") == "precious"


def test_the_real_page_can_be_published(project):
    """A new kind of file in site/ should fail here, not in the hourly job."""
    project.site = SITE_DIR
    project.publish()
    assert contents(project.out).keys() >= {"index.html", "data/status.json"}


# ---------- Refusing ----------


def broken(**changes) -> str:
    return json.dumps(valid_status() | changes)


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (None, "does not exist"),
        (broken()[:-20], "not valid JSON"),
        (broken(feeds=[]), r"breaks its schema at \$\.feeds"),
        (broken(surprise=1), "breaks its schema"),
        # Python writes this without complaint, and then no browser can read the file.
        (broken(history_days=float("nan")), "NaN is not allowed"),
    ],
)
def test_a_bad_status_changes_nothing(project, aws, status, reason):
    write(project.out / "index.html", "the last good page")
    if status is None:
        project.status.unlink()
    else:
        write(project.status, status)

    with pytest.raises(PublishError, match=reason):
        project.publish(BUCKET)

    assert contents(project.out) == {"index.html": b"the last good page"}
    assert uploaded() == {}


def test_a_page_it_cannot_describe_is_refused(project, aws):
    write(project.site / "notes.docx", "")
    with pytest.raises(PublishError, match="No content type is set for notes.docx"):
        project.publish(BUCKET)
    assert uploaded() == {}


# ---------- Uploading ----------


def test_every_file_gets_its_type_and_lifetime(project, aws):
    project.publish(BUCKET)

    files = uploaded()
    assert {name: (f["ContentType"], f["CacheControl"]) for name, f in files.items()} == {
        "index.html": ("text/html; charset=utf-8", "public, max-age=300"),
        "app.js": ("text/javascript; charset=utf-8", "public, max-age=300"),
        "styles.css": ("text/css; charset=utf-8", "public, max-age=300"),
        "data/status.json": ("application/json; charset=utf-8", "public, max-age=60"),
        "feed.xml": ("application/atom+xml; charset=utf-8", "public, max-age=60"),
        "badges/usgs.svg": ("image/svg+xml; charset=utf-8", "public, max-age=60"),
    }
    assert json.loads(files["data/status.json"]["Body"].read().decode("utf-8")) == valid_status()


def test_the_data_goes_last_and_only_the_data_is_refreshed(project, monkeypatch):
    aws = RecordingAws(monkeypatch)
    project.publish(BUCKET, "E123")
    assert aws.calls == [
        "app.js",
        "styles.css",
        "index.html",
        "badges/usgs.svg",
        "data/status.json",
        "feed.xml",
        "refresh /data/status.json",
    ]


def test_an_upload_that_stops_halfway_leaves_the_old_data_online(project, monkeypatch):
    aws = RecordingAws(monkeypatch, fail_on="index.html")
    with pytest.raises(PublishError, match="SlowDown"):
        project.publish(BUCKET, "E123")
    assert aws.calls == ["app.js", "styles.css"]


def test_every_run_asks_cloudfront_again(project, aws):
    """CloudFront ignores a request it has seen before, so two runs must not look the same."""
    cloudfront = boto3.client("cloudfront")
    origin = {"Id": "site", "DomainName": f"{BUCKET}.s3.us-east-1.amazonaws.com"}
    origin["S3OriginConfig"] = {"OriginAccessIdentity": ""}
    config = {
        "CallerReference": "test",
        "Comment": "",
        "Enabled": True,
        "Origins": {"Quantity": 1, "Items": [origin]},
        "DefaultCacheBehavior": {"TargetOriginId": "site", "ViewerProtocolPolicy": "https-only"},
    }
    distribution = cloudfront.create_distribution(DistributionConfig=config)["Distribution"]["Id"]

    project.publish(BUCKET, distribution)
    project.publish(BUCKET, distribution)

    listed = cloudfront.list_invalidations(DistributionId=distribution)["InvalidationList"]["Items"]
    requests = [
        cloudfront.get_invalidation(DistributionId=distribution, Id=item["Id"])["Invalidation"]
        for item in listed
    ]
    assert len({request["InvalidationBatch"]["CallerReference"] for request in requests}) == 2


def test_a_refusal_by_aws_is_explained(project, aws):
    with pytest.raises(PublishError, match="no-such-bucket failed: .*NoSuchBucket"):
        project.publish("no-such-bucket")
