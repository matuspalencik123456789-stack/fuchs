locals {
  repositories = ["backend", "web", "keycloak"]
}

resource "aws_ecr_repository" "this" {
  for_each             = toset(local.repositories)
  name                 = "adpilot/${each.key}"
  image_tag_mutability = "IMMUTABLE" # a tag (git SHA) always means the same image
  force_delete         = var.disposable
  image_scanning_configuration {
    scan_on_push = true
  }
  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = aws_kms_key.data.arn
  }
}

resource "aws_ecr_lifecycle_policy" "this" {
  for_each   = aws_ecr_repository.this
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "keep the 30 most recent images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 30 }
      action       = { type = "expire" }
    }]
  })
}

locals {
  image = {
    backend  = "${aws_ecr_repository.this["backend"].repository_url}:${var.app_image_tag}"
    migrate  = "${aws_ecr_repository.this["backend"].repository_url}:${local.migrate_image_tag}"
    web      = "${aws_ecr_repository.this["web"].repository_url}:${var.app_image_tag}"
    keycloak = "${aws_ecr_repository.this["keycloak"].repository_url}:${var.keycloak_image_tag}"
  }
}
