from fastapi.testclient import TestClient

from app.main import app


def test_staging_owner_auth_diagnostic_is_not_exposed():
    response = TestClient(app).get("/diagnostics/staging-owner-auth")

    assert response.status_code == 404
