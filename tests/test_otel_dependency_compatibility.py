"""Guard the FastAPI telemetry integration against the incompatible OTel 1.46 API."""

from importlib.metadata import version


def test_opentelemetry_packages_remain_on_compatible_api_line():
    """Keep fresh dependency installs below the breaking OpenTelemetry API line."""
    distributions = (
        "opentelemetry-api",
        "opentelemetry-sdk",
        "opentelemetry-exporter-otlp-proto-http",
    )
    for distribution in distributions:
        major, minor, *_ = (int(part) for part in version(distribution).split("."))
        assert (major, minor) < (1, 46), (
            f"{distribution} {version(distribution)} is outside the tested "
            "FastAPI telemetry compatibility range; keep it below 1.46"
        )
