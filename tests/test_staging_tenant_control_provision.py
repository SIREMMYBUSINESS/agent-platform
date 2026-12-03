from __future__ import annotations

import pytest

from scripts.staging_tenant_control_provision import _require_staging_database_pair


def test_accepts_only_the_expected_two_database_names_on_one_neon_host() -> None:
    host = "ep-example-pooler.c-2.us-east-2.aws.neon.tech"
    _require_staging_database_pair(
        f"postgresql://user:password@{host}/neondb?sslmode=require",
        f"postgresql://user:password@{host}/agent_platform_control_staging?sslmode=require",
    )


@pytest.mark.parametrize(
    ("regional", "control"),
    [
        (
            "postgresql://user:password@regional.neon.tech/neondb",
            "postgresql://user:password@control.neon.tech/agent_platform_control_staging",
        ),
        (
            "postgresql://user:password@example.neon.tech/production",
            "postgresql://user:password@example.neon.tech/agent_platform_control_staging",
        ),
        (
            "postgresql://user:password@example.neon.tech/neondb",
            "postgresql://user:password@example.neon.tech/neondb",
        ),
    ],
)
def test_rejects_unapproved_or_shared_database_pair(regional: str, control: str) -> None:
    with pytest.raises(RuntimeError):
        _require_staging_database_pair(regional, control)
