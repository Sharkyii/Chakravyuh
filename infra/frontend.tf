# The Next.js app is built as a static export (it has no server routes) and
# served from a private S3 bucket through CloudFront.

resource "aws_s3_bucket" "frontend" {
  bucket_prefix = "${local.name}-web-"
  force_destroy = true # rebuilt from source on every deploy
}

resource "aws_s3_bucket_public_access_block" "frontend" {
  bucket                  = aws_s3_bucket.frontend.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_cloudfront_origin_access_control" "frontend" {
  name                              = "${local.name}-web"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# The export writes /dashboard as dashboard/index.html; S3 doesn't resolve
# directory indexes behind CloudFront, so do it at the edge.
resource "aws_cloudfront_function" "index_rewrite" {
  name    = "${local.name}-index-rewrite"
  runtime = "cloudfront-js-2.0"
  publish = true
  code    = <<-EOT
    function handler(event) {
      var request = event.request;
      var uri = request.uri;
      if (uri.endsWith('/')) {
        request.uri = uri + 'index.html';
      } else if (!uri.split('/').pop().includes('.')) {
        request.uri = uri + '/index.html';
      }
      return request;
    }
  EOT
}

resource "aws_cloudfront_distribution" "frontend" {
  enabled             = true
  comment             = "${local.name} web"
  default_root_object = "index.html"
  price_class         = "PriceClass_200" # includes India edge locations

  origin {
    origin_id                = "s3"
    domain_name              = aws_s3_bucket.frontend.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.frontend.id
  }

  default_cache_behavior {
    target_origin_id       = "s3"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    compress               = true
    cache_policy_id        = "658327ea-f89d-4fab-a63d-7e88639e58f6" # Managed-CachingOptimized

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.index_rewrite.arn
    }
  }

  custom_error_response {
    error_code         = 403
    response_code      = 404
    response_page_path = "/404.html"
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

data "aws_iam_policy_document" "frontend_bucket" {
  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.frontend.arn}/*"]
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.frontend.arn]
    }
  }
}

resource "aws_s3_bucket_policy" "frontend" {
  bucket = aws_s3_bucket.frontend.id
  policy = data.aws_iam_policy_document.frontend_bucket.json
}

locals {
  web_root = "${local.repo_root}/web/next-app"
  web_files = sort(setunion(
    fileset(local.web_root, "{app,components,lib,public}/**"),
    fileset(local.web_root, "{package.json,package-lock.json,next.config.js,tailwind.config.js,postcss.config.js,postcss.config.mjs,tsconfig.json}"),
  ))
  web_hash = sha1(join(",", [for f in local.web_files : "${f}:${filesha1("${local.web_root}/${f}")}"]))
  # Function URLs end in "/"; the frontend appends paths starting with "/".
  api_base_url = trimsuffix(aws_lambda_function_url.api.function_url, "/")
}

resource "terraform_data" "frontend_deploy" {
  triggers_replace = [local.web_hash, local.api_base_url, aws_s3_bucket.frontend.id]

  provisioner "local-exec" {
    interpreter = ["bash", "-c"]
    working_dir = local.web_root
    environment = {
      NEXT_OUTPUT              = "export"
      NEXT_PUBLIC_API_BASE_URL = local.api_base_url
    }
    command = <<-EOT
      set -euo pipefail
      npm ci
      npm run build
      aws s3 sync out/ s3://${aws_s3_bucket.frontend.bucket}/ --delete --region ${var.region}
      aws cloudfront create-invalidation --distribution-id ${aws_cloudfront_distribution.frontend.id} --paths '/*' >/dev/null
    EOT
  }

  depends_on = [aws_s3_bucket_policy.frontend]
}
