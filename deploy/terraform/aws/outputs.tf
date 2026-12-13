output "url" {
  description = "Open this in a browser."
  value       = local.public_url
}

output "ecr_repositories" {
  description = "Push the images here (scripts/push-images.sh)."
  value       = { for k, r in aws_ecr_repository.images : k => r.repository_url }
}

output "anchor_bucket" {
  value = aws_s3_bucket.anchors.id
}

output "signing_key_arn" {
  value = aws_kms_key.signing.arn
}

output "trial_keys" {
  description = "Trial sign-in keys (trial_mode only): terraform output -json trial_keys"
  value       = { for k, p in random_password.trial_keys : local.trial_people[k] => p.result }
  sensitive   = true
}

output "workload_tool_urls" {
  description = "Pass these to `interlock-admin apply` as BIDS_URL and REPO_URL (workloads = true)."
  value       = { for k, t in local.workload_tools : upper("${k}_URL") => "http://tool-${k}.${local.ns}:${t.port}/mcp" }
}
