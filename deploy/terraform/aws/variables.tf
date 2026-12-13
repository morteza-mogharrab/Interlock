variable "name" {
  description = "Prefix for every resource name."
  type        = string
  default     = "interlock"
}

variable "region" {
  description = "AWS region, e.g. ca-central-1."
  type        = string
}

variable "tags" {
  description = "Extra tags for every resource."
  type        = map(string)
  default     = {}
}

variable "image_tag" {
  description = "Tag of the interlock and interlock-console images in this module's ECR repositories (scripts/push-images.sh pushes them)."
  type        = string
  default     = "1.0.0"
}

variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
}

variable "certificate_arn" {
  description = "ACM certificate for HTTPS on the load balancer. Empty: HTTP only, for a short trial."
  type        = string
  default     = ""
}

variable "public_hostname" {
  description = "Host name people use (must match the certificate). Empty: the load balancer's DNS name."
  type        = string
  default     = ""
}

variable "allowed_cidrs" {
  description = "Who may reach the load balancer."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

# --- Sign-in ---------------------------------------------------------------------------

variable "oidc_issuer" {
  description = "OIDC issuer for people (Entra ID, Okta, Keycloak, ...). Required unless trial_mode is on."
  type        = string
  default     = ""
  validation {
    condition     = var.trial_mode || startswith(var.oidc_issuer, "https://")
    error_message = "Set oidc_issuer to your identity provider's https issuer URL, or turn on trial_mode for an evaluation deployment."
  }
}

variable "oidc_jwks_url" {
  type    = string
  default = ""
}

variable "oidc_audience" {
  type    = string
  default = "interlock-control-plane"
}

variable "oidc_console_client_id" {
  description = "Public (PKCE) client id the console signs in with."
  type        = string
  default     = "interlock-console"
}

variable "trial_mode" {
  description = "Sign in with generated keys instead of OIDC and load the synthetic demo tenant. For evaluation only: never with real data."
  type        = bool
  default     = false
}

# --- Model provider ----------------------------------------------------------------------

variable "model_provider" {
  description = "mock (offline, scripted) or anthropic."
  type        = string
  default     = "mock"
  validation {
    condition     = contains(["mock", "anthropic"], var.model_provider)
    error_message = "model_provider must be mock or anthropic."
  }
}

variable "anthropic_api_key" {
  description = "Only the gateway receives it, from Secrets Manager. Leave empty with the mock provider."
  type        = string
  default     = ""
  sensitive   = true
}

# --- Temporal ----------------------------------------------------------------------------

variable "temporal_address" {
  description = "Temporal Cloud endpoint (namespace.account.tmprl.cloud:7233). Empty runs a single Temporal server on ECS against the RDS instance (evaluation grade)."
  type        = string
  default     = ""
}

variable "temporal_namespace" {
  type    = string
  default = "default"
}

variable "temporal_api_key" {
  description = "Temporal Cloud API key."
  type        = string
  default     = ""
  sensitive   = true
}

# --- Sizing ------------------------------------------------------------------------------

variable "db_instance_class" {
  type    = string
  default = "db.t4g.medium"
}

variable "db_multi_az" {
  type    = bool
  default = false
}

variable "gateway_count" {
  description = "Gateway replicas. Rate limits are shared through Postgres, so any number works."
  type        = number
  default     = 2
}

variable "anchor_retention_days" {
  description = "Object Lock retention for audit anchors (compliance mode: cannot be shortened)."
  type        = number
  default     = 2557
}

variable "anchor_schedule" {
  description = "How often to sign and store an audit anchor."
  type        = string
  default     = "rate(1 hour)"
}

variable "workloads" {
  description = "Also run the Bid Intelligence and coding-factory tool servers (from the interlock-workloads image) so the two v1.0 workloads can be applied."
  type        = bool
  default     = false
}

variable "deletion_protection" {
  description = "Protect the database and the anchor bucket from terraform destroy."
  type        = bool
  default     = true
}

variable "admin_email" {
  description = "The first admin (must match the email claim from your OIDC provider)."
  type        = string
  default     = ""
}
