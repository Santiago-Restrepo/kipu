"""User configuration, stored outside the repo in KIPU_HOME (default ~/.kipu)."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    pass


def home() -> Path:
    return Path(os.environ.get("KIPU_HOME", Path.home() / ".kipu"))


def config_path() -> Path:
    return home() / "config.toml"


def db_path() -> Path:
    return home() / "kipu.db"


@dataclass
class Config:
    email: str
    keychain_service: str = "kipu-imap"  # credential-store service holding the app password
    country: str = "co"
    # How your own name appears in bank emails; transfers to/from these are internal.
    owner_names: list[str] = field(default_factory=list)


def load() -> Config:
    path = config_path()
    if not path.exists():
        raise ConfigError("No config found. Run `kipu init` first.")
    data = tomllib.loads(path.read_text())
    mail = data.get("mail", {})
    if "address" not in mail:
        raise ConfigError(f"{path} is missing [mail] address.")
    return Config(
        email=mail["address"],
        keychain_service=mail.get("keychain_service", "kipu-imap"),
        country=data.get("country", "co"),
        owner_names=list(data.get("owner", {}).get("names", [])),
    )


def save(cfg: Config) -> Path:
    home().mkdir(parents=True, exist_ok=True)
    path = config_path()
    names = ", ".join(json.dumps(n, ensure_ascii=False) for n in cfg.owner_names)
    path.write_text(
        f'country = "{cfg.country}"\n\n'
        "[mail]\n"
        f'address = "{cfg.email}"\n'
        f'keychain_service = "{cfg.keychain_service}"\n\n'
        "[owner]\n"
        f"names = [{names}]\n"
    )
    return path
