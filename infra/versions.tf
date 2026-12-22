terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.9"
    }
  }

  # State is kept locally in infra/terraform.tfstate (gitignored). It holds
  # the database password and the Upstash token in plain text, so keep it
  # private and backed up.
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
