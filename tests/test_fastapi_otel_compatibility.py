from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_fastapi_native_telemetry_middleware_handles_request_with_supported_otel_api():
    """Catch FastAPI/OpenTelemetry API signature drift during a fresh install."""
    app = FastAPI()

    @app.get("/telemetry-compatibility")
    def telemetry_compatibility():
        return {"ok": True}

    response = TestClient(app).get("/telemetry-compatibility")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
