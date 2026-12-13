locals {
  scheme               = var.certificate_arn != "" ? "https" : "http"
  host                 = var.public_hostname != "" ? var.public_hostname : aws_lb.main.dns_name
  public_url           = "${local.scheme}://${local.host}"
  ns                   = aws_service_discovery_private_dns_namespace.main.name
  image                = "${aws_ecr_repository.images["interlock"].repository_url}:${var.image_tag}"
  console_img          = "${aws_ecr_repository.images["interlock-console"].repository_url}:${var.image_tag}"
  workloads_img        = "${aws_ecr_repository.images["interlock-workloads"].repository_url}:${var.image_tag}"
  self_hosted_temporal = var.temporal_address == ""
  temporal_address     = local.self_hosted_temporal ? "temporal.${local.ns}:7233" : var.temporal_address

  core_tools = {
    documents = { port = 9101, command = "interlock-tool-documents", image = local.image }
    email     = { port = 9102, command = "interlock-tool-email", image = local.image }
    sql       = { port = 9103, command = "interlock-tool-sql", image = local.image }
    changes   = { port = 9104, command = "interlock-tool-changes", image = local.image }
    code      = { port = 9105, command = "interlock-tool-code", image = local.image }
  }
  # The two v1.0 workloads' tool servers. They are not seeded: `interlock-admin apply`
  # registers them through the API, exactly as on a laptop (docs/operating/aws.md).
  workload_tools = var.workloads ? {
    bids = { port = 9201, command = "bids-server", image = local.workloads_img }
    repo = { port = 9202, command = "repo-server", image = local.workloads_img }
  } : {}
  tools             = merge(local.core_tools, local.workload_tools)
  seed_tool_servers = join(",", [for k, t in local.core_tools : "${k}=http://tool-${k}.${local.ns}:${t.port}/mcp"])

  common_env = [for k, v in {
    INTERLOCK_ENVIRONMENT           = var.trial_mode ? "trial" : "production"
    INTERLOCK_DATABASE_URL          = local.database_url
    INTERLOCK_POLICY_DIR            = "/app/policies"
    INTERLOCK_SEED_TOOL_SERVERS     = local.seed_tool_servers
    INTERLOCK_JWKS_URL              = "http://control-plane.${local.ns}:8000/.well-known/jwks.json"
    INTERLOCK_SIGNING_BACKEND       = "kms"
    INTERLOCK_KMS_KEY_IDS           = aws_kms_key.signing.arn
    INTERLOCK_AWS_REGION            = var.region
    INTERLOCK_RATE_LIMIT_BACKEND    = "db"
    INTERLOCK_ANCHOR_BACKEND        = "s3"
    INTERLOCK_ANCHOR_S3_BUCKET      = aws_s3_bucket.anchors.id
    INTERLOCK_ANCHOR_RETENTION_DAYS = tostring(var.anchor_retention_days)
    INTERLOCK_TEMPORAL_ADDRESS      = local.temporal_address
    INTERLOCK_TEMPORAL_NAMESPACE    = var.temporal_namespace
    INTERLOCK_OIDC_ISSUER           = var.oidc_issuer
    INTERLOCK_OIDC_JWKS_URL         = var.oidc_jwks_url
    INTERLOCK_OIDC_AUDIENCE         = var.oidc_audience
    INTERLOCK_CORS_ORIGINS          = local.public_url
    INTERLOCK_CONSOLE_URL           = local.public_url
    INTERLOCK_TOOL_MANIFEST_TOFU    = var.trial_mode ? "true" : "false"
    INTERLOCK_BOOTSTRAP_ADMIN       = var.admin_email
    INTERLOCK_MODEL_PROVIDER        = var.model_provider
    INTERLOCK_SEED_DEMO             = var.trial_mode ? "true" : "false"
  } : { name = k, value = v }]

  secret_env = concat(
    [{ name = "INTERLOCK_DATABASE_PASSWORD", valueFrom = "${local.db_secret_arn}:password::" }],
    [for k, s in aws_secretsmanager_secret.app : {
      name      = "INTERLOCK_${upper(k)}"
      valueFrom = s.arn
    } if k != "anthropic_api_key"],
  )

  log = {
    logDriver = "awslogs"
    options = {
      awslogs-group         = aws_cloudwatch_log_group.main.name
      awslogs-region        = var.region
      awslogs-stream-prefix = "ecs"
    }
  }
}

resource "aws_ecs_cluster" "main" {
  name = var.name
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_cloudwatch_log_group" "main" {
  name              = "/${var.name}"
  retention_in_days = 90
}

resource "aws_service_discovery_private_dns_namespace" "main" {
  name = "${var.name}.internal"
  vpc  = aws_vpc.main.id
}

resource "aws_service_discovery_service" "svc" {
  for_each = toset(concat(
    ["control-plane", "gateway"],
    [for k in keys(local.tools) : "tool-${k}"],
    local.self_hosted_temporal ? ["temporal"] : [],
  ))
  name = each.key
  dns_config {
    namespace_id   = aws_service_discovery_private_dns_namespace.main.id
    routing_policy = "MULTIVALUE"
    dns_records {
      ttl  = 10
      type = "A"
    }
  }
  health_check_custom_config {
    failure_threshold = 1
  }
}

# --- IAM -------------------------------------------------------------------------------

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name_prefix        = "${var.name}-exec-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = concat([local.db_secret_arn], [for s in aws_secretsmanager_secret.app : s.arn])
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

# Only the control plane (and the anchor job, which runs its image) may sign and anchor.
resource "aws_iam_role" "control_plane" {
  name_prefix        = "${var.name}-cp-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

data "aws_iam_policy_document" "control_plane" {
  statement {
    actions   = ["kms:Sign", "kms:GetPublicKey", "kms:DescribeKey"]
    resources = [aws_kms_key.signing.arn]
  }
  statement {
    actions   = ["s3:PutObject", "s3:PutObjectRetention", "s3:GetObject"]
    resources = ["${aws_s3_bucket.anchors.arn}/*"]
  }
  statement {
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.anchors.arn]
  }
}

resource "aws_iam_role_policy" "control_plane" {
  role   = aws_iam_role.control_plane.id
  policy = data.aws_iam_policy_document.control_plane.json
}

# Every other service runs with a role that can do nothing in AWS.
resource "aws_iam_role" "service" {
  name_prefix        = "${var.name}-svc-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

# --- Task definitions ------------------------------------------------------------------

resource "aws_ecs_task_definition" "control_plane" {
  family                   = "${var.name}-control-plane"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.control_plane.arn
  container_definitions = jsonencode([
    {
      name             = "migrate"
      image            = local.image
      essential        = false
      command          = ["sh", "-c", "alembic upgrade head && python -m interlock_control_plane.seed"]
      environment      = local.common_env
      secrets          = local.secret_env
      logConfiguration = local.log
    },
    {
      name             = "control-plane"
      image            = local.image
      essential        = true
      command          = ["interlock-control-plane"]
      portMappings     = [{ containerPort = 8000 }]
      environment      = concat(local.common_env, [{ name = "INTERLOCK_HOST", value = "0.0.0.0" }, { name = "INTERLOCK_PORT", value = "8000" }])
      secrets          = local.secret_env
      dependsOn        = [{ containerName = "migrate", condition = "SUCCESS" }]
      logConfiguration = local.log
      healthCheck = {
        command  = ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz', timeout=3)"]
        interval = 15
        retries  = 5
      }
    },
  ])
}

resource "aws_ecs_task_definition" "gateway" {
  family                   = "${var.name}-gateway"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.service.arn
  container_definitions = jsonencode([{
    name         = "gateway"
    image        = local.image
    essential    = true
    command      = ["interlock-gateway"]
    portMappings = [{ containerPort = 8080 }]
    environment  = concat(local.common_env, [{ name = "INTERLOCK_HOST", value = "0.0.0.0" }, { name = "INTERLOCK_PORT", value = "8080" }])
    # Only the gateway ever receives the model provider key (ADR 0012).
    secrets = concat(local.secret_env, contains(keys(aws_secretsmanager_secret.app), "anthropic_api_key") ? [
      { name = "ANTHROPIC_API_KEY", valueFrom = aws_secretsmanager_secret.app["anthropic_api_key"].arn }
    ] : [])
    logConfiguration = local.log
  }])
}

resource "aws_ecs_task_definition" "worker" {
  family                   = "${var.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.service.arn
  container_definitions = jsonencode([{
    name      = "worker"
    image     = local.image
    essential = true
    command   = ["interlock-worker"]
    # Like the agents network in Compose: the worker gets its service key and the
    # workflow payload key, and nothing else: no database URL, no model or tool secrets.
    environment = [
      { name = "INTERLOCK_ENVIRONMENT", value = var.trial_mode ? "trial" : "production" },
      { name = "INTERLOCK_TEMPORAL_ADDRESS", value = local.temporal_address },
      { name = "INTERLOCK_TEMPORAL_NAMESPACE", value = var.temporal_namespace },
      { name = "INTERLOCK_CP_URL", value = "http://control-plane.${local.ns}:8000" },
      { name = "INTERLOCK_GATEWAY_URL", value = "http://gateway.${local.ns}:8080" },
    ]
    secrets = [for k, s in aws_secretsmanager_secret.app : {
      name      = "INTERLOCK_${upper(k)}"
      valueFrom = s.arn
    } if contains(["worker_api_key", "temporal_payload_key", "temporal_api_key"], k)]
    logConfiguration = local.log
  }])
}

resource "aws_ecs_task_definition" "console" {
  family                   = "${var.name}-console"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.service.arn
  container_definitions = jsonencode([{
    name         = "console"
    image        = local.console_img
    essential    = true
    portMappings = [{ containerPort = 8080 }]
    environment = [
      { name = "INTERLOCK_CP_URL", value = local.public_url },
      { name = "INTERLOCK_OIDC_AUTHORITY", value = var.oidc_issuer != "" ? var.oidc_issuer : "${local.public_url}/no-oidc" },
      { name = "INTERLOCK_OIDC_CLIENT_ID", value = var.oidc_console_client_id },
    ]
    logConfiguration = local.log
  }])
}

resource "aws_ecs_task_definition" "tool" {
  for_each                 = local.tools
  family                   = "${var.name}-tool-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.service.arn
  volume {
    name = "scratch"
  }
  container_definitions = jsonencode([{
    name                   = "tool"
    image                  = each.value.image
    essential              = true
    command                = [each.value.command]
    readonlyRootFilesystem = each.key == "code"
    portMappings           = [{ containerPort = each.value.port }]
    mountPoints            = [{ sourceVolume = "scratch", containerPath = "/tmp" }]
    environment = [
      { name = "INTERLOCK_HOST", value = "0.0.0.0" },
      { name = "INTERLOCK_PORT", value = tostring(each.value.port) },
      { name = "INTERLOCK_ALLOWED_HOSTS", value = "tool-${each.key}.${local.ns}:${each.value.port}" },
      { name = "INTERLOCK_DATA_DIR", value = "/app/data/aurora" },
      { name = "INTERLOCK_OUTBOX", value = "/tmp/outbox" },
      { name = "BIDS_OUTBOX", value = "/tmp/outbox/bids" },
      { name = "FACTORY_DIR", value = "/tmp/factory" },
    ]
    logConfiguration = local.log
  }])
}

resource "aws_ecs_task_definition" "temporal" {
  count                    = local.self_hosted_temporal ? 1 : 0
  family                   = "${var.name}-temporal"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 1024
  memory                   = 2048
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.service.arn
  container_definitions = jsonencode([{
    name         = "temporal"
    image        = "temporalio/auto-setup:1.25"
    essential    = true
    portMappings = [{ containerPort = 7233 }]
    environment = [
      { name = "DB", value = "postgres12" },
      { name = "DB_PORT", value = "5432" },
      { name = "POSTGRES_USER", value = "interlock" },
      { name = "POSTGRES_SEEDS", value = aws_db_instance.main.address },
      { name = "POSTGRES_TLS_ENABLED", value = "true" },
      { name = "POSTGRES_TLS_DISABLE_HOST_VERIFICATION", value = "true" },
    ]
    secrets          = [{ name = "POSTGRES_PWD", valueFrom = "${local.db_secret_arn}:password::" }]
    logConfiguration = local.log
  }])
}

# --- Services --------------------------------------------------------------------------

locals {
  services = merge(
    {
      control-plane = { td = aws_ecs_task_definition.control_plane.arn, count = 2, subnets = aws_subnet.app[*].id, sg = aws_security_group.app.id, lb = "control-plane", port = 8000, discovery = "control-plane", container = "control-plane" }
      gateway       = { td = aws_ecs_task_definition.gateway.arn, count = var.gateway_count, subnets = aws_subnet.app[*].id, sg = aws_security_group.app.id, lb = "gateway", port = 8080, discovery = "gateway", container = "gateway" }
      worker        = { td = aws_ecs_task_definition.worker.arn, count = 2, subnets = aws_subnet.app[*].id, sg = aws_security_group.agents.id, lb = "", port = 0, discovery = "", container = "worker" }
      console       = { td = aws_ecs_task_definition.console.arn, count = 1, subnets = aws_subnet.app[*].id, sg = aws_security_group.app.id, lb = "console", port = 8080, discovery = "", container = "console" }
    },
    { for k, t in local.tools : "tool-${k}" => { td = aws_ecs_task_definition.tool[k].arn, count = 1, subnets = aws_subnet.isolated[*].id, sg = aws_security_group.tools.id, lb = "", port = t.port, discovery = "tool-${k}", container = "tool" } },
    local.self_hosted_temporal ? { temporal = { td = aws_ecs_task_definition.temporal[0].arn, count = 1, subnets = aws_subnet.app[*].id, sg = aws_security_group.app.id, lb = "", port = 7233, discovery = "temporal", container = "temporal" } } : {},
  )
}

resource "aws_ecs_service" "svc" {
  for_each               = local.services
  name                   = each.key
  cluster                = aws_ecs_cluster.main.id
  task_definition        = each.value.td
  desired_count          = each.value.count
  launch_type            = "FARGATE"
  enable_execute_command = false
  propagate_tags         = "SERVICE"

  network_configuration {
    subnets          = each.value.subnets
    security_groups  = [each.value.sg]
    assign_public_ip = false
  }

  dynamic "load_balancer" {
    for_each = each.value.lb != "" ? [1] : []
    content {
      target_group_arn = aws_lb_target_group.tg[each.value.lb].arn
      container_name   = each.value.container
      container_port   = each.value.port
    }
  }

  dynamic "service_registries" {
    for_each = each.value.discovery != "" ? [1] : []
    content {
      registry_arn = aws_service_discovery_service.svc[each.value.discovery].arn
    }
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
}

# --- Signed audit anchors on a schedule ------------------------------------------------

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name_prefix        = "${var.name}-sched-"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

data "aws_iam_policy_document" "scheduler" {
  statement {
    actions   = ["ecs:RunTask"]
    resources = [replace(aws_ecs_task_definition.control_plane.arn, "/:\\d+$/", ":*")]
  }
  statement {
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.execution.arn, aws_iam_role.control_plane.arn]
  }
}

resource "aws_iam_role_policy" "scheduler" {
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler.json
}

resource "aws_scheduler_schedule" "anchor" {
  name                = "${var.name}-audit-anchor"
  schedule_expression = var.anchor_schedule
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_ecs_cluster.main.arn
    role_arn = aws_iam_role.scheduler.arn
    ecs_parameters {
      task_definition_arn = aws_ecs_task_definition.control_plane.arn
      launch_type         = "FARGATE"
      network_configuration {
        subnets          = aws_subnet.app[*].id
        security_groups  = [aws_security_group.app.id]
        assign_public_ip = false
      }
    }
    input = jsonencode({
      containerOverrides = [
        { name = "migrate", command = ["true"] },
        { name = "control-plane", command = ["interlock-admin", "anchor"] },
      ]
    })
  }
}
