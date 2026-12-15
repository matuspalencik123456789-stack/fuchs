terraform {
  # >= 1.11: S3-native state locking (use_lockfile), ephemeral values, write-only arguments.
  required_version = ">= 1.11, < 2.0"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }
  # Steady state: bootstrap's own state lives in the bucket it creates, under
  # bootstrap/terraform.tfstate (encrypted with the state key). The CI roles cannot read it: their
  # S3 and KMS permissions are limited to the staging/ prefix. Applied by a human administrator
  # only — never by CI. The FIRST run (bucket does not exist yet) uses a local override and then
  # migrates; see ../README.md "1. Bootstrap the account".
  backend "s3" {
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project     = "adpilot"
      Environment = "shared"
      ManagedBy   = "terraform"
      Stack       = "bootstrap"
      Repository  = "${var.github_owner}/${var.github_repository_name}"
    }
  }
}
