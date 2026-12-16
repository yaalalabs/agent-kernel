provider "azurerm" {
  features {
    persist_id_on_create_before_polling_for_completion = true
  }
  resource_provider_registrations = "none"
}

# Signs in as Terraform does for azurerm (az login, or the ARM_* variables of a service principal).
provider "azuread" {}

terraform {
  required_version = ">= 1.9.5, <= 1.16.7"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "5.11.0"
    }
    azuread = {
      source  = "hashicorp/azuread"
      version = "3.10.0"
    }
    time = {
      source  = "hashicorp/time"
      version = "0.14.2"
    }
  }
}
