# The measurement history: a private bucket that only the hourly job reads and writes.

locals {
  # Bucket names are shared by everyone on AWS. Ending with the account number makes ours unique.
  data_bucket_name = "${var.project_name}-data-${data.aws_caller_identity.current.account_id}"
}

resource "aws_s3_bucket" "data" {
  bucket = local.data_bucket_name

  # Past hours cannot be measured again once the feeds stop offering them, so Terraform must
  # refuse any plan that deletes this bucket. docs/aws-setup.md shows how to lift the guard.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket = aws_s3_bucket.data.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# A rerun replaces files. Versioning keeps the replaced copies for a while, so a bug that
# overwrites good measurements can be undone.
resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    id     = "remove-leftovers"
    status = "Enabled"

    # An empty filter means every file. The current copy of a file is never removed.
    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 30
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  # The rule for replaced copies only makes sense once versioning is on.
  depends_on = [aws_s3_bucket_versioning.data]
}
