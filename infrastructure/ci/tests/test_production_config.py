"""Every setting the production OpenTofu passes to the API must be one the API reads.

`Settings` ignores unknown variables, so a misspelt name fails silently: staging ran for weeks on
`DB_HOST` while the code read `SOLUS_DATABASE_URL`.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PRODUCTION = ROOT / "infrastructure/aws/production"
API = ROOT / "packages/api/src/solus_api"


def _known_settings() -> set[str]:
    fields: set[str] = set()
    for module in ("core/config.py", "toolkb/sharing.py"):
        fields |= set(re.findall(r"^    ([a-z][a-z0-9_]*):", (API / module).read_text(), re.M))
    # Read by the image's entrypoint, not by Settings.
    entrypoint = (ROOT / "infrastructure/docker/api.Dockerfile").read_text()
    return {f"SOLUS_{name.upper()}" for name in fields} | set(
        re.findall(r"\$\{(SOLUS_[A-Z0-9_]+):-", entrypoint)
    )


def _configured() -> set[str]:
    text = (PRODUCTION / "config.tf").read_text()
    return set(re.findall(r"^\s*(SOLUS_[A-Z0-9_]+)\s*=", text, re.M))


def test_every_configured_name_is_read_by_the_api() -> None:
    configured = _configured()
    assert len(configured) > 15, "the names were not found: did config.tf move?"
    assert configured - _known_settings() == set()


def test_the_settings_production_cannot_run_without_are_configured() -> None:
    assert {
        "SOLUS_APP_ENV",
        "SOLUS_AWS_REGION",
        "SOLUS_DATABASE_URL",
        "SOLUS_REDIS_URL",
        "SOLUS_SUPABASE_URL",
        "SOLUS_SUPABASE_JWT_SECRET",
        "SOLUS_ARTIFACT_S3_BUCKET",
        "SOLUS_CAD_STORE_S3_BUCKET",
        "SOLUS_PUBLIC_API_BASE_URL",
        "SOLUS_STRIPE_WEBHOOK_SECRET",
        "SOLUS_TOOLKB_VOTE_SALT",
    } <= _configured()


def test_no_generated_password_can_reach_the_state_file() -> None:
    text = "".join(path.read_text() for path in PRODUCTION.glob("*.tf"))
    assert 'resource "random_password"' not in text
    assert not re.search(r"^\s*(password|auth_token|secret_string)\s*=", text, re.M)
