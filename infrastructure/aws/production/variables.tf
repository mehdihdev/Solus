variable "alarm_email" {
  description = "Where alarms go. AWS emails it a confirmation link that must be clicked. Null: alarms reach nobody."
  type        = string
  default     = null
}

variable "image_tag" {
  description = "Commit SHA of the image to run. Null builds everything except the HTTPS listener and the services."
  type        = string
  default     = null

  validation {
    condition     = var.image_tag == null || can(regex("^[0-9a-f]{8,40}$", var.image_tag))
    error_message = "Use the commit SHA the image was built from, never a moving tag such as latest."
  }
}

variable "supabase_url" {
  description = "https://<project>.supabase.co of the production project."
  type        = string
  default     = ""
}

variable "cors_origins" {
  description = "Origins allowed to call the API from a renderer. Never \"null\"."
  type        = list(string)
  default     = ["app://solus"]

  validation {
    condition     = !contains(var.cors_origins, "null") && !contains(var.cors_origins, "*")
    error_message = "\"null\" and \"*\" would let any page call the API."
  }
}

variable "oauth_redirect_app" {
  description = "Where the browser lands after a connector's OAuth sign-in. The code defaults to localhost."
  type        = string
  default     = "https://solusforge.com/"

  validation {
    condition     = startswith(var.oauth_redirect_app, "https://")
    error_message = "Customers' browsers must land on a public https page."
  }
}

variable "stripe_plan_prices" {
  description = "Printed by `stripe-setup bootstrap`."
  type        = map(string)
  default     = {}
}

variable "stripe_pack_credits" {
  description = "Printed by `stripe-setup bootstrap`."
  type        = map(number)
  default     = {}
}

variable "stripe_pack_usd" {
  description = "Whole-dollar price shown beside each credit pack, by Stripe price id."
  type        = map(number)
  default     = {}
}

variable "stripe_trial_days" {
  description = "Days of trial on a new subscription. The code defaults to 14; ADR-024 says one month."
  type        = number
  default     = 14
}

variable "staff_user_ids" {
  description = "Solus users.id values (not Supabase ids) of Solus staff."
  type        = list(string)
  default     = []
}

variable "first_party_publisher_id" {
  description = "The staff users.id that publishes the built-in extensions."
  type        = string
  default     = ""
}

variable "optional_secrets" {
  description = "Optional secrets to inject. Give the secret a value first: ECS will not start a task whose secret is empty."
  type        = set(string)
  default     = []

  validation {
    condition     = length(setsubtract(var.optional_secrets, local.optional_secret_names)) == 0
    error_message = "Unknown name. The choices are in local.optional_secret_names (config.tf)."
  }
}

variable "extra_environment" {
  description = "More plain settings, such as SOLUS_GITHUB_CLIENT_ID. Never a secret."
  type        = map(string)
  default     = {}

  validation {
    condition = alltrue([
      for name in keys(var.extra_environment) :
      startswith(name, "SOLUS_")
      && !contains(keys(local.secret_names), name)
      && !can(regex("SECRET|_KEY|PASSWORD|_DSN|_SALT|TOKEN", name))
    ])
    error_message = "Names start with SOLUS_, and secrets belong in Secrets Manager."
  }
}

variable "credentials_version" {
  description = "Raise by one to generate new database and Redis passwords, then redeploy."
  type        = number
  default     = 1
}
