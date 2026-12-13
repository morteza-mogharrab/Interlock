# Evaluation deployment: synthetic demo data, generated sign-in keys, offline mock model,
# self-hosted Temporal, HTTP on the load balancer's DNS name. Never put real data in it.
# Copy to ../terraform.tfvars and set region (and allowed_cidrs to your own IP).

name                = "interlock"
region              = "ca-central-1"
trial_mode          = true
workloads           = true
allowed_cidrs       = ["0.0.0.0/0"] # better: ["203.0.113.7/32"], your own address
deletion_protection = false         # so `terraform destroy` removes everything
