from opspilot.settings import Settings


def test_settings_defaults() -> None:
    settings = Settings()
    assert settings.model_diagnose == "glm-5.3"
    assert settings.opencode_base_url.startswith("https://opencode.ai")


def test_tool_settings_defaults() -> None:
    settings = Settings()
    assert settings.loki_url == "http://localhost:3100"
    assert settings.mcp_prometheus_command == "mcp-prometheus"
    assert settings.mcp_prometheus_args == []
