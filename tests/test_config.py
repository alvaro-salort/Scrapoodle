from unittest.mock import Mock

import pytest

from moodle_scraper.config import (
    DEFAULT_BASE_URL,
    ScraperConfig,
    load_config,
    prompt_for_base_url,
    prompt_for_credentials,
    prompt_retry_credentials,
)


def test_prompt_for_missing_base_url():
    input_func = Mock(return_value="https://moodle.example.edu")
    config = ScraperConfig(base_url="")

    prompt_for_base_url(config, input_func)

    assert config.base_url == "https://moodle.example.edu/"
    input_func.assert_called_once_with(f"URL base de Moodle [Enter = {DEFAULT_BASE_URL}]: ")


def test_prompt_for_base_url_uses_default_on_enter():
    input_func = Mock(return_value="")
    config = ScraperConfig(base_url="")

    prompt_for_base_url(config, input_func)

    assert config.base_url == DEFAULT_BASE_URL


def test_prompt_does_not_replace_configured_base_url():
    input_func = Mock()
    config = ScraperConfig(base_url="https://moodle.example.edu/")

    prompt_for_base_url(config, input_func)

    assert config.base_url == "https://moodle.example.edu/"
    input_func.assert_not_called()


def test_load_config_keeps_missing_base_url_empty(tmp_path, monkeypatch):
    monkeypatch.delenv("MOODLE_BASE_URL", raising=False)

    config = load_config(env_path=tmp_path / "missing.env")

    assert config.base_url == ""


def test_load_config_ignores_commented_base_url(tmp_path, monkeypatch):
    monkeypatch.delenv("MOODLE_BASE_URL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("# MOODLE_BASE_URL=https://comentada.test/\nMAX_WORKERS=5\n", encoding="utf-8")

    config = load_config(env_path=env_file)

    assert config.base_url == ""
    assert config.max_workers == 5


def test_load_config_raises_on_invalid_numeric_value(tmp_path, monkeypatch):
    monkeypatch.delenv("MAX_WORKERS", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("MAX_WORKERS=no_es_numero\n", encoding="utf-8")

    with pytest.raises(ValueError, match="MAX_WORKERS"):
        load_config(env_path=env_file)


def test_prompt_for_missing_credentials():
    input_func = Mock(return_value="usuario")
    password_func = Mock(return_value="secreto")
    config = ScraperConfig()

    prompt_for_credentials(config, input_func, password_func)

    assert config.user == "usuario"
    assert config.password == "secreto"
    input_func.assert_called_once_with("Usuario de Moodle (Enter para usar cookie de sesión): ")
    password_func.assert_called_once_with("Contraseña de Moodle (entrada oculta): ")


def test_prompt_falls_back_to_session_cookie():
    input_func = Mock(return_value="")
    password_func = Mock(return_value="cookie-secreta")
    config = ScraperConfig()

    prompt_for_credentials(config, input_func, password_func)

    assert config.user == ""
    assert config.session_cookie == "cookie-secreta"
    password_func.assert_called_once_with("Cookie MoodleSession (entrada oculta): ")


def test_prompt_does_not_replace_configured_credentials():
    input_func = Mock()
    password_func = Mock()
    config = ScraperConfig(user="usuario", password="secreto")

    prompt_for_credentials(config, input_func, password_func)

    assert config.user == "usuario"
    assert config.password == "secreto"
    input_func.assert_not_called()
    password_func.assert_not_called()


def test_prompt_is_skipped_for_session_cookie():
    input_func = Mock()
    password_func = Mock()
    config = ScraperConfig(session_cookie="cookie")

    prompt_for_credentials(config, input_func, password_func)

    input_func.assert_not_called()
    password_func.assert_not_called()


def test_prompt_retry_credentials_reprompts_only_password_by_default():
    input_func = Mock(return_value="s")
    password_func = Mock(return_value="nueva_clave")
    config = ScraperConfig(user="alvaro", password="clave_vieja")

    retried = prompt_retry_credentials(config, input_func, password_func)

    assert retried is True
    assert config.user == "alvaro"
    assert config.password == "nueva_clave"
    password_func.assert_called_once_with("Contraseña de Moodle (entrada oculta): ")


def test_prompt_retry_credentials_allows_changing_user():
    input_func = Mock(side_effect=["u", "nuevo_usuario"])
    password_func = Mock(return_value="nueva_clave")
    config = ScraperConfig(user="alvaro", password="clave_vieja")

    retried = prompt_retry_credentials(config, input_func, password_func)

    assert retried is True
    assert config.user == "nuevo_usuario"
    assert config.password == "nueva_clave"


def test_prompt_retry_credentials_cancel_on_no_or_eof():
    config = ScraperConfig(user="alvaro", password="clave_vieja")
    assert prompt_retry_credentials(config, Mock(return_value="n"), Mock()) is False
    assert prompt_retry_credentials(config, Mock(side_effect=EOFError), Mock()) is False
