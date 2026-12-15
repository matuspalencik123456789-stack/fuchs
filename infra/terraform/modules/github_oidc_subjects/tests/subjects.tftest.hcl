# terraform test — runs offline (no providers).
variables {
  owner          = "matuspalencik123456789-stack"
  owner_id       = "271151704"
  repository     = "fuchs"
  repository_id  = "1477607508"
  trusted_branch = "main"
}

run "immutable_subjects_for_this_repository" {
  command = plan
  assert {
    condition     = output.branch_subject == "repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:ref:refs/heads/main"
    error_message = "branch subject must use the immutable owner@id/repo@id format"
  }
  assert {
    condition     = output.environment_subject == "repo:matuspalencik123456789-stack@271151704/fuchs@1477607508:environment:staging"
    error_message = "environment subject must use the immutable format"
  }
  assert {
    condition     = !strcontains(output.branch_subject, "*") && !strcontains(output.environment_subject, "*")
    error_message = "subjects must never contain wildcards"
  }
}

run "legacy_format_only_when_explicitly_requested" {
  command = plan
  variables {
    subject_format = "legacy"
  }
  assert {
    condition     = output.branch_subject == "repo:matuspalencik123456789-stack/fuchs:ref:refs/heads/main"
    error_message = "legacy format mismatch"
  }
}

run "rejects_wildcard_branch" {
  command = plan
  variables {
    trusted_branch = "*"
  }
  expect_failures = [var.trusted_branch]
}

run "rejects_agent_branches" {
  command = plan
  variables {
    trusted_branch = "claude/bold-hopper-9hx02l"
  }
  expect_failures = [var.trusted_branch]
}

run "rejects_glob_branch" {
  command = plan
  variables {
    trusted_branch = "release/*"
  }
  expect_failures = [var.trusted_branch]
}

run "rejects_non_numeric_ids" {
  command = plan
  variables {
    repository_id = "fuchs"
  }
  expect_failures = [var.repository_id]
}
