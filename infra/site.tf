# The public page. Its bucket is private too: visitors only ever talk to CloudFront.
# With use_cloudfront = false the distribution is left out, the bucket stays empty, and GitHub Pages
# serves the page.

resource "aws_s3_bucket" "site" {
  bucket = "${var.project_name}-site-${data.aws_caller_identity.current.account_id}"

  # Safe to delete with its files, because every run uploads them again.
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "site" {
  bucket = aws_s3_bucket.site.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "site" {
  bucket = aws_s3_bucket.site.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Lets the bucket recognise requests that really come from our distribution.
resource "aws_cloudfront_origin_access_control" "site" {
  name                              = aws_s3_bucket.site.id
  description                       = "Signs requests to the private site bucket"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

data "aws_iam_policy_document" "site_bucket" {
  count = var.use_cloudfront ? 1 : 0

  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.site.arn}/*"]

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    # Without this, anyone's CloudFront distribution could be pointed at our bucket.
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.site[0].arn]
    }
  }
}

resource "aws_s3_bucket_policy" "site" {
  count = var.use_cloudfront ? 1 : 0

  bucket = aws_s3_bucket.site.id
  policy = data.aws_iam_policy_document.site_bucket[0].json
}

locals {
  # The page is made only of its own files, so everything else is blocked. No exception for
  # inline styles is needed: the page's script sets positions through element.style, which this
  # policy allows. site/index.html repeats these rules, except the last, which browsers accept
  # only as a header.
  content_security_policy = [
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    "connect-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ]
}

resource "aws_cloudfront_response_headers_policy" "site" {
  name    = "${var.project_name}-security-headers"
  comment = "Security headers for the public page"

  security_headers_config {
    content_security_policy {
      content_security_policy = join("; ", local.content_security_policy)
      override                = true
    }

    # Always use HTTPS for the next year (HSTS).
    strict_transport_security {
      access_control_max_age_sec = 31536000
      override                   = true
    }

    # Browsers must not guess file types. publish.py sends the right one with every file.
    content_type_options {
      override = true
    }

    # No other site may show this page inside its own.
    frame_options {
      frame_option = "DENY"
      override     = true
    }

    referrer_policy {
      referrer_policy = "strict-origin-when-cross-origin"
      override        = true
    }
  }
}

# This policy, managed by AWS, keeps each file for as long as its own Cache-Control header says.
# publish.py sets that to one minute for the data and five minutes for the rest.
data "aws_cloudfront_cache_policy" "follow_file_headers" {
  name = "Managed-CachingOptimized"
}

resource "aws_cloudfront_distribution" "site" {
  count = var.use_cloudfront ? 1 : 0

  enabled             = true
  comment             = "${var.project_name}: public page"
  default_root_object = "index.html"
  is_ipv6_enabled     = true
  http_version        = "http2and3"

  # The cheapest group of locations. Visitors elsewhere still get the page, a little slower.
  price_class = "PriceClass_100"

  origin {
    origin_id                = "site-bucket"
    domain_name              = aws_s3_bucket.site.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.site.id
  }

  default_cache_behavior {
    target_origin_id           = "site-bucket"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.follow_file_headers.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.site.id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
      locations        = []
    }
  }

  # The free *.cloudfront.net certificate. With it AWS fixes the oldest accepted TLS version at
  # 1.0. Requiring 1.2 needs a domain name of our own.
  viewer_certificate {
    cloudfront_default_certificate = true
  }
}
