# One host name, routed by path: the console at /, the control plane API at /v1 and
# /.well-known, the gateway at /mcp and /model (for agents that run outside the VPC).

resource "aws_lb" "main" {
  name                       = var.name
  load_balancer_type         = "application"
  subnets                    = aws_subnet.public[*].id
  security_groups            = [aws_security_group.alb.id]
  drop_invalid_header_fields = true
}

locals {
  target_groups = {
    console       = { port = 8080, health = "/" }
    control-plane = { port = 8000, health = "/healthz" }
    gateway       = { port = 8080, health = "/readyz" }
  }
  routes = {
    control-plane = { priority = 10, paths = ["/v1/*", "/.well-known/*", "/healthz", "/docs*", "/openapi.json"] }
    gateway       = { priority = 20, paths = ["/mcp/*", "/model/*", "/readyz"] }
  }
}

resource "aws_lb_target_group" "tg" {
  for_each    = local.target_groups
  name_prefix = substr(replace(each.key, "-", ""), 0, 6)
  port        = each.value.port
  protocol    = "HTTP"
  target_type = "ip"
  vpc_id      = aws_vpc.main.id
  health_check {
    path    = each.value.health
    matcher = "200"
  }
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.main.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type             = var.certificate_arn != "" ? "redirect" : "forward"
    target_group_arn = var.certificate_arn != "" ? null : aws_lb_target_group.tg["console"].arn
    dynamic "redirect" {
      for_each = var.certificate_arn != "" ? [1] : []
      content {
        port        = "443"
        protocol    = "HTTPS"
        status_code = "HTTP_301"
      }
    }
  }
}

resource "aws_lb_listener" "https" {
  count             = var.certificate_arn != "" ? 1 : 0
  load_balancer_arn = aws_lb.main.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.certificate_arn
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.tg["console"].arn
  }
}

resource "aws_lb_listener_rule" "route" {
  for_each     = local.routes
  listener_arn = var.certificate_arn != "" ? aws_lb_listener.https[0].arn : aws_lb_listener.http.arn
  priority     = each.value.priority
  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.tg[each.key].arn
  }
  condition {
    path_pattern {
      values = each.value.paths
    }
  }
}
