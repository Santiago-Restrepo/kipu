import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Never read the real ~/.kipu (accounts, config, database) from tests."""
    home = tmp_path / "kipu-home"
    home.mkdir()
    monkeypatch.setenv("KIPU_HOME", str(home))
    return home
