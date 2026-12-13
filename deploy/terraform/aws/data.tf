# --- Database ------------------------------------------------------------------------
# RDS manages the master password in Secrets Manager; tasks receive it as
# INTERLOCK_DATABASE_PASSWORD and it never appears in a URL or a task definition.

resource "aws_db_subnet_group" "main" {
  name       = var.name
  subnet_ids = aws_subnet.isolated[*].id
}

resource "aws_db_instance" "main" {
  identifier                      = var.name
  engine                          = "postgres"
  engine_version                  = "16"
  instance_class                  = var.db_instance_class
  allocated_storage               = 20
  max_allocated_storage           = 200
  storage_encrypted               = true
  publicly_accessible             = false
  db_name                         = "interlock"
  username                        = "interlock"
  manage_master_user_password     = true
  db_subnet_group_name            = aws_db_subnet_group.main.name
  vpc_security_group_ids          = [aws_security_group.db.id]
  multi_az                        = var.db_multi_az
  backup_retention_period         = 14
  deletion_protection             = var.deletion_protection
  skip_final_snapshot             = !var.deletion_protection
  final_snapshot_identifier       = var.deletion_protection ? "${var.name}-final" : null
  performance_insights_enabled    = true
  auto_minor_version_upgrade      = true
  enabled_cloudwatch_logs_exports = ["postgresql"]
}

locals {
  db_secret_arn = aws_db_instance.main.master_user_secret[0].secret_arn
  database_url  = "postgresql+psycopg://interlock@${aws_db_instance.main.address}:5432/interlock"
}

# --- Run-token signing key in KMS ------------------------------------------------------
# The private key never leaves KMS; the control plane may only Sign and GetPublicKey.

resource "aws_kms_key" "signing" {
  description              = "${var.name} run-token and audit-anchor signing"
  customer_master_key_spec = "RSA_2048"
  key_usage                = "SIGN_VERIFY"
  deletion_window_in_days  = 30
}

resource "aws_kms_alias" "signing" {
  name          = "alias/${var.name}-signing"
  target_key_id = aws_kms_key.signing.key_id
}

# --- Audit anchors: S3 with Object Lock in compliance mode ------------------------------

resource "aws_s3_bucket" "anchors" {
  bucket_prefix       = "${var.name}-anchors-"
  object_lock_enabled = true
  force_destroy       = false
}

resource "aws_s3_bucket_versioning" "anchors" {
  bucket = aws_s3_bucket.anchors.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_object_lock_configuration" "anchors" {
  bucket = aws_s3_bucket.anchors.id
  rule {
    default_retention {
      mode = "COMPLIANCE"
      days = var.anchor_retention_days
    }
  }
  depends_on = [aws_s3_bucket_versioning.anchors]
}

resource "aws_s3_bucket_public_access_block" "anchors" {
  bucket                  = aws_s3_bucket.anchors.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "anchors" {
  bucket = aws_s3_bucket.anchors.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "aws:kms"
    }
  }
}

# --- Secrets ---------------------------------------------------------------------------

resource "random_bytes" "temporal_payload_key" {
  length = 32
}

resource "random_password" "worker_key" {
  length  = 48
  special = false
}

resource "random_password" "trial_keys" {
  for_each = var.trial_mode ? toset(["admin", "pm", "lead", "director", "procurement", "reviewer"]) : toset([])
  length   = 40
  special  = false
}

locals {
  trial_people = {
    admin       = "admin@aurora-energy.example"
    pm          = "pm.aurora@aurora-energy.example"
    lead        = "controls.lead@aurora-energy.example"
    director    = "director@aurora-energy.example"
    procurement = "procurement.lead@aurora-energy.example"
    reviewer    = "code.reviewer@aurora-energy.example"
  }
  dev_api_keys = join(",", [for k, p in random_password.trial_keys : "${p.result}:${local.trial_people[k]}"])
  secrets = merge(
    {
      worker_api_key       = random_password.worker_key.result
      temporal_payload_key = random_bytes.temporal_payload_key.hex
    },
    var.trial_mode ? { dev_api_keys = local.dev_api_keys } : {},
    var.anthropic_api_key != "" ? { anthropic_api_key = var.anthropic_api_key } : {},
    var.temporal_api_key != "" ? { temporal_api_key = var.temporal_api_key } : {},
  )
}

locals {
  # Names decided from non-secret facts, so for_each never depends on a secret value.
  secret_names = concat(
    ["worker_api_key", "temporal_payload_key"],
    var.trial_mode ? ["dev_api_keys"] : [],
    nonsensitive(var.anthropic_api_key != "") ? ["anthropic_api_key"] : [],
    nonsensitive(var.temporal_api_key != "") ? ["temporal_api_key"] : [],
  )
}

resource "aws_secretsmanager_secret" "app" {
  for_each                = toset(local.secret_names)
  name_prefix             = "${var.name}/${each.key}-"
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret_version" "app" {
  for_each      = aws_secretsmanager_secret.app
  secret_id     = each.value.id
  secret_string = local.secrets[each.key]
}

# --- Images ------------------------------------------------------------------------------

resource "aws_ecr_repository" "images" {
  for_each             = toset(["interlock", "interlock-console", "interlock-workloads"])
  name                 = "${var.name}/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = !var.deletion_protection
  image_scanning_configuration {
    scan_on_push = true
  }
}
