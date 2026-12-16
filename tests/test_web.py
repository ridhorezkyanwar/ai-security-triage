import pytest
from pathlib import Path

from fastapi.testclient import TestClient

from triage.web import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def default_local_test_environment(monkeypatch):
    # Tests opt into local mode unless a specific test checks the hosted secure default.
    monkeypatch.setenv("REQUIRE_AUTH", "false")
    monkeypatch.delenv("VERCEL", raising=False)


def test_health_does_not_expose_api_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-do-not-return")
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["groq_key_configured"] is True
    assert response.json()["template_ready"] is True
    assert "test-secret-do-not-return" not in response.text


def test_vercel_config_includes_templates_in_function_bundle():
    import json

    config = Path(__file__).resolve().parents[1] / "vercel.json"
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["functions"]["app.py"]["includeFiles"] == "templates/**"


def test_public_stylesheet_is_packaged_for_vercel_cdn():
    css = Path(__file__).resolve().parents[1] / "public" / "static" / "styles.css"
    assert css.is_file()
    assert ".topbar" in css.read_text(encoding="utf-8")


def test_local_static_route_serves_stylesheet():
    response = client.get("/static/styles.css")
    assert response.status_code == 200
    assert ".topbar" in response.text


def test_homepage_renders_groq_mode():
    response = client.get("/")
    assert response.status_code == 200
    assert "AI Security Triage Agent" in response.text
    assert "Groq cloud AI" in response.text
    assert "Ollama local AI" not in response.text
    assert "Jev API" not in response.text


def test_demo_api_works_without_api_key(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    response = client.post("/api/triage", json={
        "mode": "demo",
        "report": "Synthetic cross-site scripting report. Endpoint: /search. No confirmed proof yet.",
    })
    assert response.status_code == 200
    data = response.json()
    assert data["mode"] == "demo"
    assert data["category"] == "xss"
    assert data["manual_review_required"] is True


def test_groq_mode_fails_clearly_without_key(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    response = client.post("/api/triage", json={
        "mode": "groq",
        "report": "Synthetic report text that is long enough for input validation.",
    })
    assert response.status_code == 400
    assert "GROQ_API_KEY" in response.json()["detail"]


def test_groq_api_error_is_returned_as_safe_502(monkeypatch):
    from triage.groq_client import GroqAPIError

    monkeypatch.setenv("GROQ_API_KEY", "test-key")

    def fail_classify(self, report):
        raise GroqAPIError("Groq rate limit or quota reached (HTTP 429).")

    monkeypatch.setattr("triage.groq_client.GroqClient.classify", fail_classify)
    response = client.post("/api/triage", json={
        "mode": "groq",
        "report": "Synthetic report text that is long enough for input validation.",
    })
    assert response.status_code == 502
    assert "429" in response.json()["detail"]


def test_too_short_report_is_rejected():
    response = client.post("/api/triage", json={"mode": "demo", "report": "tiny"})
    assert response.status_code == 422


def test_triage_rejects_oversized_raw_request_body(monkeypatch):
    monkeypatch.setenv("REQUIRE_AUTH", "false")
    body = b'{"mode":"demo","report":"' + b"a" * (84 * 1024) + b'"}'
    response = client.post(
        "/api/triage",
        content=body,
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["detail"] == "Request body is too large."


def test_triage_rejects_unexpected_request_fields():
    response = client.post("/api/triage", json={
        "mode": "demo",
        "report": "Synthetic report text that is long enough for request validation.",
        "api_key": "must-not-be-accepted",
    })
    assert response.status_code == 422


def test_triage_request_schema_remains_in_openapi():
    schema = client.get("/openapi.json").json()["paths"]["/api/triage"]["post"]
    request_schema = schema["requestBody"]["content"]["application/json"]["schema"]
    assert request_schema["properties"]["report"]["maxLength"] == 20_000
    assert request_schema["properties"]["mode"]["enum"] == ["demo", "groq"]
    assert request_schema["additionalProperties"] is False


def test_auth_defaults_to_required_if_environment_is_missing(monkeypatch):
    monkeypatch.delenv("REQUIRE_AUTH", raising=False)
    monkeypatch.delenv("APP_ACCESS_PASSWORD", raising=False)
    response = client.get("/")
    assert response.status_code == 503
    assert "locked" in response.text.lower()


def test_required_auth_fails_closed_if_password_missing(monkeypatch):
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.delenv("APP_ACCESS_PASSWORD", raising=False)

    # Health checks remain reachable for hosting platforms, but app/API routes stay locked.
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 503
    response = client.post("/api/triage", json={
        "mode": "demo",
        "report": "Synthetic report content long enough to pass request validation.",
    })
    assert response.status_code == 503


def test_optional_basic_auth_protects_ui_when_configured(monkeypatch):
    monkeypatch.setenv("APP_ACCESS_USERNAME", "analyst")
    monkeypatch.setenv("APP_ACCESS_PASSWORD", "test-password")
    assert client.get("/").status_code == 401
    response = client.get("/", auth=("analyst", "test-password"))
    assert response.status_code == 200
    assert client.get("/health").status_code == 200
    monkeypatch.delenv("APP_ACCESS_PASSWORD", raising=False)
    monkeypatch.delenv("APP_ACCESS_USERNAME", raising=False)

def test_public_demo_page_is_available_while_main_app_requires_auth(monkeypatch):
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.setenv("APP_ACCESS_PASSWORD", "test-password")
    response = client.get("/demo")
    assert response.status_code == 200
    assert "Public Rules-Only Demo" in response.text
    assert "Public rules-only demo — no AI/API provider" in response.text
    assert '<option value="groq">' not in response.text
    assert "fetch(apiEndpoint" in response.text
    assert "Your report is sent to this app's server" in response.text
    assert client.get("/").status_code == 401
    assert client.get("/api/models").status_code == 401


def test_public_demo_api_forces_rules_only_mode_without_calling_groq(monkeypatch):
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.setenv("APP_ACCESS_PASSWORD", "test-password")
    monkeypatch.setenv("GROQ_API_KEY", "must-not-be-used")

    def fail_if_groq_is_called(self, report):
        raise AssertionError("Public demo must never call Groq.")

    monkeypatch.setattr("triage.groq_client.GroqClient.classify", fail_if_groq_is_called)
    response = client.post("/api/demo", json={
        "report": "Synthetic cross-site scripting report. Endpoint: /search. No confirmed proof yet.",
    })
    assert response.status_code == 200
    assert response.json()["mode"] == "demo"
    assert response.json()["category"] == "xss"


def test_public_demo_rejects_mode_override(monkeypatch):
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.setenv("APP_ACCESS_PASSWORD", "test-password")
    response = client.post("/api/demo", json={
        "report": "Synthetic report text, sufficiently long for validation.",
        "mode": "groq",
    })
    assert response.status_code == 422


def test_public_demo_rejects_oversized_content_length(monkeypatch):
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.setenv("APP_ACCESS_PASSWORD", "test-password")
    response = client.post(
        "/api/demo",
        content=b'{"report":"' + b"a" * (84 * 1024) + b'"}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413



def test_audit_log_is_structured_and_excludes_report_and_credentials(monkeypatch, caplog):
    import json
    import logging

    report_marker = "PRIVATE-REPORT-MARKER: synthetic report for audit-log redaction testing."
    api_key = "test-secret-that-must-never-appear-in-audit-logs"
    monkeypatch.setenv("GROQ_API_KEY", api_key)
    caplog.set_level(logging.INFO, logger="triage.audit")

    response = client.post("/api/triage", json={
        "mode": "demo",
        "report": report_marker,
    })

    assert response.status_code == 200
    assert response.headers.get("X-Request-ID")
    records = [record.getMessage() for record in caplog.records if record.name == "triage.audit"]
    assert records
    event = json.loads(records[-1])
    assert event["event"] == "http_request"
    assert event["request_id"] == response.headers["X-Request-ID"]
    assert event["method"] == "POST"
    assert event["path"] == "/api/triage"
    assert event["status_code"] == 200
    assert isinstance(event["duration_ms"], (int, float))
    assert report_marker not in records[-1]
    assert api_key not in records[-1]
