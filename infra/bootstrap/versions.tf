terraform {
  required_version = "~> 1.14.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # Partial backend: bucket comes from backend.hcl, written by scripts/bootstrap.ps1|sh.
  # The very first apply runs with a local backend override, then migrates state into
  # the bucket it just created (chicken-and-egg solved without manual console work).
  backend "s3" {
    key          = "bootstrap/terraform.tfstate"
    region       = "ap-southeast-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = var.project
      ManagedBy = "terraform"
      Layer     = "bootstrap"
      Repo      = "aws-ai-platform-ops"
    }
  }
}
