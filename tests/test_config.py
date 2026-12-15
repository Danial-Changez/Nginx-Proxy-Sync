import importlib

import nginx_proxy_sync.config as config


def test_truenas_key_comes_from_the_file_when_named(monkeypatch, tmp_path):
    secret = tmp_path / "key"
    secret.write_text("from-file\n")
    monkeypatch.setenv("TRUENAS_API_KEY", "from-env")
    monkeypatch.setenv("TRUENAS_API_KEY_FILE", str(secret))
    assert importlib.reload(config).TRUENAS_API_KEY == "from-file"


def test_truenas_key_falls_back_to_the_variable(monkeypatch):
    monkeypatch.setenv("TRUENAS_API_KEY", "from-env")
    monkeypatch.delenv("TRUENAS_API_KEY_FILE", raising=False)
    assert importlib.reload(config).TRUENAS_API_KEY == "from-env"
