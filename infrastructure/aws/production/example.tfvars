# Copy to production.auto.tfvars (ignored by git) and fill in. Nothing here is a secret: secrets go
# in Secrets Manager.

alarm_email = "alerts@example.com"

# --- Second stage: set these once the certificate is issued, the secrets have values and the image
# is pushed.
# image_tag    = "<commit SHA>"
# supabase_url = "https://<project>.supabase.co"
# stripe_plan_prices  = { "basic:month" = "price_..." }
# stripe_pack_credits = { "price_..." = 1000 }
# stripe_pack_usd     = { "price_..." = 10 }

# --- Connectors: fill the secret first, then name it here.
# optional_secrets  = ["SOLUS_GITHUB_CLIENT_SECRET"]
# extra_environment = { SOLUS_GITHUB_CLIENT_ID = "..." }

# --- After the first staff sign-in (Solus users.id, not the Supabase id).
# staff_user_ids           = ["<uuid>"]
# first_party_publisher_id = "<uuid>"
