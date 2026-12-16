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


def test_investigation_settings_defaults() -> None:
    settings = Settings()
    assert settings.investigation_single_agent is False
    assert settings.investigation_budget_tokens == 8000
    assert settings.investigation_max_steps == 8
    assert settings.investigation_timeout_s == 30.0
    assert settings.investigation_no_gain_limit == 2


def test_context_and_diagnose_settings_defaults() -> None:
    settings = Settings()
    assert settings.context_token_budget == 12000
    assert settings.context_compaction_threshold == 0.8
    assert settings.diagnose_confidence_threshold == 0.7
    assert settings.diagnose_max_rounds == 3
    assert settings.diagnose_token_budget == 24000
