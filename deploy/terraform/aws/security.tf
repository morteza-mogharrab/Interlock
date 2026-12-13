# Security groups mirror the Compose networks (ADR 0001, ADR 0009):
#   agents  the worker: reaches the control plane, the gateway and Temporal, nothing else in
#           the VPC (no database, no tool server)
#   app     control plane, gateway, console, Temporal
#   tools   tool servers, the code sandbox included: accept only app services, talk only to
#           the VPC endpoints; they cannot reach the database or each other
#   db      Postgres: accepts only app services

resource "aws_security_group" "alb" {
  name   = "${var.name}-alb"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }
  ingress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = [var.vpc_cidr]
  }
}

resource "aws_security_group" "app" {
  name        = "${var.name}-app"
  description = "Control plane, gateway, worker, console, Temporal"
  vpc_id      = aws_vpc.main.id
  ingress {
    description     = "from the load balancer"
    from_port       = 0
    to_port         = 65535
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }
  ingress {
    description = "between app services"
    from_port   = 0
    to_port     = 65535
    protocol    = "tcp"
    self        = true
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "tools" {
  name        = "${var.name}-tools"
  description = "MCP tool servers: reachable only from the gateway"
  vpc_id      = aws_vpc.main.id
  ingress {
    from_port       = 9100
    to_port         = 9299
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
  egress {
    description     = "interface VPC endpoints (ECR, logs) only"
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    security_groups = [aws_security_group.endpoints.id]
  }
  egress {
    description     = "S3 gateway endpoint (image layers)"
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    prefix_list_ids = [aws_vpc_endpoint.s3.prefix_list_id]
  }
}

resource "aws_security_group" "agents" {
  name        = "${var.name}-agents"
  description = "Agent workers: control plane, gateway and Temporal only"
  vpc_id      = aws_vpc.main.id
  egress {
    description     = "control plane 8000, gateway 8080, self-hosted Temporal 7233"
    from_port       = 7233
    to_port         = 8080
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
  egress {
    description = "AWS APIs, ECR and Temporal Cloud (443) through the NAT gateway"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "Temporal Cloud"
    from_port   = 7233
    to_port     = 7233
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "db" {
  name   = "${var.name}-db"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
}

resource "aws_security_group" "endpoints" {
  name   = "${var.name}-endpoints"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }
}

# A separate rule: inline rules on both groups would reference each other (a cycle).
resource "aws_vpc_security_group_ingress_rule" "app_from_agents" {
  security_group_id            = aws_security_group.app.id
  description                  = "from the worker: Temporal 7233, control plane 8000, gateway 8080"
  ip_protocol                  = "tcp"
  from_port                    = 7233
  to_port                      = 8080
  referenced_security_group_id = aws_security_group.agents.id
}
