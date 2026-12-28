# Production infrastructure — account 090618480275, us-east-1

OpenTofu for `https://api.solusforge.com`: network, RDS Postgres, Valkey, buckets, secrets, load
balancer, WAF, the API and worker on Fargate, alarms and the audit trail. Staging
(`344838028176`) is not managed here, and the provider refuses to run against it.

**Nothing is applied without a human's go-ahead** on the plan.

**Status, 2026-12-28:** all three steps are applied. The API and worker run image `721eb855483e` and pass
`/readyz` on the load balancer. `api.solusforge.com` still points at staging until its DNS record changes.

## Apply it

Sign in first: `aws sso login --profile solus-prod`. All commands run from this directory.

### 1. State bucket (once)

```sh
tofu -chdir=bootstrap init
tofu -chdir=bootstrap apply
```

### 2. Foundation

Copy `example.tfvars` to `production.auto.tfvars` and set `alarm_email` (without it, alarms
reach nobody). Leave `image_tag` unset.

```sh
tofu init
tofu import aws_acm_certificate.api \
  arn:aws:acm:us-east-1:090618480275:certificate/f937940a-5704-4653-9782-ac775572a8fc
tofu apply
```

The import adopts the certificate that was requested by hand. Skipping it creates a second one, which
would need its own DNS record.

RDS Multi-AZ takes the longest. Billing starts here. Then:

- Add the `certificate_dns_record` output as a CNAME in Squarespace. Squarespace appends the domain,
  so drop `.solusforge.com.` from the host.
- Skip the CNAME if the certificate already says **Issued**: it was requested by hand and is only
  adopted here.
- Click the confirmation link in the AWS alarm email.
- Fill each secret in the `secrets_to_fill` output, in the console, as plain text.
- Put the provider keys at `solus/connectors/{anthropic,openai,google,brave}_api_key`, as plain text.
  `stripe-setup put-key` writes the Stripe one.

### 3. Image

Build from a commit, never from the working tree. The image is arm64, which this Mac builds natively.

```sh
TAG=$(git rev-parse --short=12 HEAD)
REPO=$(tofu output -raw image_repository)
aws ecr get-login-password --profile solus-prod --region us-east-1 \
  | docker login --username AWS --password-stdin "${REPO%%/*}"
git -C ../../.. archive HEAD \
  | docker build --platform linux/arm64 -f infrastructure/docker/api.Dockerfile -t "$REPO:$TAG" -
docker push "$REPO:$TAG"
echo "$TAG"
```

### 4. Services

Wait until the certificate says **Issued**. Set `image_tag`, `supabase_url` and the Stripe maps in
`production.auto.tfvars`, then `tofu apply`. It waits for the API to be healthy before it starts the
worker; the first boot runs every migration.

Check it before any DNS change:

```sh
curl --connect-to "api.solusforge.com:443:$(tofu output -raw load_balancer):443" \
  https://api.solusforge.com/readyz
```

### 5. Cutover

Point the `api` CNAME at the `load_balancer` output, TTL 300.

## Later

| Task                                                               | How                                                                                                                                                                                           |
| ------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Deploy                                                             | Step 3, then change `image_tag` and apply                                                                                                                                                     |
| Roll back                                                          | Set the previous `image_tag` and apply. Migrations are not undone                                                                                                                             |
| Turn on a connector                                                | Fill its secret, add its name to `optional_secrets`, put its client id in `extra_environment`, apply                                                                                          |
| New database and Redis passwords                                   | Raise `credentials_version`, apply, then restart both services so they read the new values. After a leak, do it twice: AWS documents that rotating a Redis token keeps the previous one valid |
| An apply stopped after creating RDS or Redis but before its secret | Same as above: the stored password may not match, and raising the version rewrites both sides                                                                                                 |

## Safety

- Generated passwords are ephemeral and write-only: they are never in the plan or the state.
- The API runs exactly one task, because companion bridges and bench sessions live in its memory.
- The database, load balancer and buckets are protected from deletion.
- This is the organization's management account, so service control policies do not apply to it.

## Known limits

Left out on purpose, from `../PRODUCTION-LAUNCH-PLAN.md`:

- The installer bucket and its CDN (B5, B7): they belong to the desktop release.
- A separate migration task (B6): with one API task, the container's own start-up migration is enough.
- Performance Insights, a job-queue depth alarm and an outside uptime check (B4, B8).
- GitLab deploys: production deploys are run by hand for now.

A new database starts with `extension_catalog: pending` at `/readyz`. It clears once a staff member has
signed in and `staff_user_ids` and `first_party_publisher_id` are set and applied.

## Tests

```sh
tofu init -backend=false && tofu test                              # offline, creates nothing
uv run pytest infrastructure/ci/tests/test_production_config.py    # from the repository root
```
