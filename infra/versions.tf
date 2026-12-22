terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # State is kept locally in infra/terraform.tfstate (gitignored). It holds
  # the Upstash token in plain text, so keep it private and backed up. (The
  # database password is kept by RDS in Secrets Manager, not in state.)
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = var.project
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  name      = var.project
  repo_root = abspath("${path.module}/..")
  azs       = slice(data.aws_availability_zones.available.names, 0, 2)
}
