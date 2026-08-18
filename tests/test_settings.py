from __future__ import annotations

from app.config import Settings

def test_settings():
    settings = Settings()
    assert settings.local_snapshot_path
    assert settings.docker_image
    assert settings.openai_model
    assert settings.openai_base_url
    assert settings.openai_api_key


def test_reasoning_effort_defaults_to_none_without_env():
    settings = Settings(
        _env_file=None,
        openai_base_url="http://localhost:1/v1",
        openai_api_key="test-key",
    )
    assert settings.openai_reasoning_effort is None


if __name__ == "__main__":
    test_settings()
