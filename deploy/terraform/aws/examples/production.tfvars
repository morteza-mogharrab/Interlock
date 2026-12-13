# Production: people sign in with your identity provider, Claude through the gateway,
# Temporal Cloud, HTTPS on your own hostname. Copy to ../terraform.tfvars and fill in.
# Pass secrets through the environment, not this file:
#   export TF_VAR_anthropic_api_key=... TF_VAR_temporal_api_key=...

name            = "interlock"
region          = "ca-central-1"
public_hostname = "interlock.example.com"
certificate_arn = "arn:aws:acm:ca-central-1:111122223333:certificate/REPLACE-ME"
allowed_cidrs   = ["10.0.0.0/8"] # your corporate ranges or VPN egress

oidc_issuer            = "https://login.microsoftonline.com/REPLACE-TENANT-ID/v2.0"
oidc_jwks_url          = "https://login.microsoftonline.com/REPLACE-TENANT-ID/discovery/v2.0/keys"
oidc_audience          = "api://interlock-control-plane"
oidc_console_client_id = "REPLACE-CONSOLE-CLIENT-ID"
admin_email            = "first.admin@example.com"

model_provider     = "anthropic"
temporal_address   = "interlock.REPLACE.tmprl.cloud:7233"
temporal_namespace = "interlock.REPLACE"

db_instance_class   = "db.r7g.large"
db_multi_az         = true
gateway_count       = 3
deletion_protection = true
