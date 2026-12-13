terraform {
  required_version = ">= 1.9" # validations that refer to other variables
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = merge({ Application = "interlock", ManagedBy = "terraform" }, var.tags)
  }
}
