# One backend image for both Lambdas (API and retrain worker). Terraform
# rebuilds and pushes it whenever a file that goes into it changes; the
# image tag is a hash of those files.

resource "aws_ecr_repository" "backend" {
  name                 = "${local.name}-backend"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "backend" {
  repository = aws_ecr_repository.backend.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the 10 most recent images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}

locals {
  backend_files = sort([
    for f in setunion(
      fileset(local.repo_root, "src/**/*.py"),
      fileset(local.repo_root, "stage5/**"),
      fileset(local.repo_root, "web/*.py"),
      # The frontend is built into the same image (Dockerfile "web" stage).
      fileset(local.repo_root, "web/next-app/{app,components,lib,public}/**"),
      fileset(local.repo_root, "web/next-app/{package.json,package-lock.json,next.config.js,tailwind.config.js,postcss.config.js,postcss.config.mjs,tsconfig.json}"),
      fileset(local.repo_root, "data/generated/stage5/baseline/stage2/**"),
      fileset(local.repo_root, "data/generated/stage5/combined/**"),
      toset(["Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock"]),
    ) : f if !strcontains(f, "__pycache__") && !endswith(f, ".log")
  ])
  backend_hash = sha1(join(",", [for f in local.backend_files : "${f}:${filesha1("${local.repo_root}/${f}")}"]))
  backend_tag  = substr(local.backend_hash, 0, 20)
  registry     = "${data.aws_caller_identity.current.account_id}.dkr.ecr.${var.region}.amazonaws.com"
}

resource "terraform_data" "backend_image" {
  triggers_replace = [local.backend_tag, aws_ecr_repository.backend.repository_url]

  lifecycle {
    precondition {
      condition     = length(fileset(local.repo_root, "data/generated/stage5/combined/**")) > 0
      error_message = "The image's datasets are missing. Run `make deploy-data` (or `make deploy`) first."
    }
  }

  provisioner "local-exec" {
    interpreter = ["bash", "-c"]
    working_dir = local.repo_root
    command     = <<-EOT
      set -euo pipefail
      aws ecr get-login-password --region ${var.region} \
        | docker login --username AWS --password-stdin ${local.registry}
      # --provenance=false: Lambda only accepts a plain image manifest, not
      # the manifest list buildx produces when it attaches attestations.
      docker build --platform linux/amd64 --provenance=false \
        -t ${aws_ecr_repository.backend.repository_url}:${local.backend_tag} .
      docker push ${aws_ecr_repository.backend.repository_url}:${local.backend_tag}
    EOT
  }
}

data "aws_ecr_image" "backend" {
  repository_name = aws_ecr_repository.backend.name
  image_tag       = local.backend_tag
  depends_on      = [terraform_data.backend_image]
}

locals {
  backend_image_uri = "${aws_ecr_repository.backend.repository_url}@${data.aws_ecr_image.backend.image_digest}"
}
