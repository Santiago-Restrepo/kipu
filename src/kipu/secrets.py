"""Read and store secrets in the OS credential store. Secrets never touch config files or the DB.

macOS: the login Keychain through the `security` tool. Items it creates list `security` as a trusted
app, so reading them never pops up a Keychain prompt (useful for the unattended daily sync).
Elsewhere (Windows Credential Manager, Linux Secret Service): the `keyring` package.
"""

from __future__ import annotations

import getpass
import subprocess
import sys

IMAP_SERVICE = "kipu-imap"  # account: the Gmail address
PDF_SERVICE = "kipu-pdf"  # account: "default"; the password that opens statement PDFs (usually your ID number)
PDF_ACCOUNT = "default"


class SecretNotFound(Exception):
    pass


class SecretStoreError(Exception):
    pass


def _macos() -> bool:
    return sys.platform == "darwin"


def get_password(service: str, account: str) -> str:
    value = _get_macos(service, account) if _macos() else None
    if value is None:
        value = _get_keyring(service, account)
    if value is None:
        hint = "kipu secret pdf" if service == PDF_SERVICE else "kipu secret imap"
        raise SecretNotFound(
            f"No password stored for service={service!r} account={account!r}. Store it with: {hint}"
        )
    return _clean(value)


def has_password(service: str, account: str) -> bool:
    try:
        get_password(service, account)
        return True
    except SecretNotFound:
        return False


def prompt_and_store(service: str, account: str, label: str) -> None:
    """Ask for a secret on the terminal (never echoed) and store it."""
    if _macos():
        # `security` asks for the value itself (twice), so it never passes through kipu.
        if not sys.stdin.isatty():
            raise SecretStoreError(f"Run this in a terminal to type the {label}.")
        print(f"Enter the {label} when asked.", flush=True)
        result = subprocess.run(["security", "add-generic-password", "-U", "-a", account, "-s", service, "-w"])
        if result.returncode != 0:
            raise SecretStoreError(f"The macOS Keychain did not store the {label}.")
        if not (_get_macos(service, account) or "").strip():
            subprocess.run(["security", "delete-generic-password", "-a", account, "-s", service], capture_output=True)
            raise SecretStoreError(f"The {label} was empty; nothing stored.")
        return
    value = getpass.getpass(f"{label}: ")
    if not value or value != getpass.getpass(f"{label} (again): "):
        raise SecretStoreError("Empty, or the two entries did not match.")
    try:
        import keyring

        keyring.set_password(service, account, value)
    except Exception as e:  # keyring.errors.KeyringError, or no backend at all
        raise SecretStoreError(f"No usable credential store: {e}") from e


def _clean(value: str) -> str:
    # Google shows app passwords in groups of four; the spaces are cosmetic.
    return value.strip().replace(" ", "")


def _get_macos(service: str, account: str) -> str | None:
    result = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
        capture_output=True,
        text=True,
    )
    return result.stdout if result.returncode == 0 else None


def _get_keyring(service: str, account: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(service, account)
    except Exception:  # no backend (headless Linux), locked store...
        return None
