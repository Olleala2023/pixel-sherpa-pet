"""Где лежит ключ API и прокси OpenRouter: диспетчер учётных данных Windows (через keyring)
или переменная окружения (только для ключа).

Ключ и прокси не пишутся ни в config.toml, ни в базу, ни в лог. Сохранённый из окна «Настройки»
ключ важнее переменной: так другой человек может подставить свой ключ, не трогая переменные окружения.
"""
from __future__ import annotations

import logging
import os
from urllib.parse import urlparse

log = logging.getLogger("brain.keystore")
SERVICE = "Sherpa brain"
ENV = {"openrouter": "OPENROUTER_API_KEY"}
PROXY_NAME = "openrouter_proxy"  # отдельная учётка: URL с паролем, не путать с ключом API


def _kr():
    import keyring  # лениво: без пакета работает только переменная окружения

    return keyring


def get_key(provider: str) -> tuple[str | None, str | None]:
    """(ключ, откуда): откуда — 'windows', 'env' или None."""
    try:
        k = _kr().get_password(SERVICE, provider)
        if k:
            return k, "windows"
    except Exception as e:  # noqa: BLE001
        log.warning("не прочитал ключ из диспетчера учётных данных: %s", type(e).__name__)
    k = os.environ.get(ENV.get(provider, ""), "")
    return (k, "env") if k else (None, None)


def set_key(provider: str, key: str) -> None:
    _kr().set_password(SERVICE, provider, key)


def delete_key(provider: str) -> None:
    try:
        _kr().delete_password(SERVICE, provider)
    except Exception as e:  # noqa: BLE001 — ключа и не было
        log.info("удалять нечего: %s", type(e).__name__)


def get_proxy() -> str | None:
    """URL прокси для OpenRouter или None. Только Windows Credential Manager — без env."""
    try:
        p = _kr().get_password(SERVICE, PROXY_NAME)
        return p or None
    except Exception as e:  # noqa: BLE001
        log.warning("не прочитал прокси из диспетчера учётных данных: %s", type(e).__name__)
        return None


def set_proxy(url: str) -> None:
    _kr().set_password(SERVICE, PROXY_NAME, url)


def delete_proxy() -> None:
    try:
        _kr().delete_password(SERVICE, PROXY_NAME)
    except Exception as e:  # noqa: BLE001 — прокси и не было
        log.info("прокси удалять нечего: %s", type(e).__name__)


def mask_proxy(url: str | None) -> str | None:
    """Маска для UI/API: socks5h://***@host:port — пароль и логин не отдаём."""
    if not url:
        return None
    try:
        p = urlparse(url.strip())
    except Exception:  # noqa: BLE001
        return "•••"
    if not p.scheme or not p.hostname:
        return "•••"
    host = p.hostname
    port = f":{p.port}" if p.port else ""
    if p.username or p.password:
        return f"{p.scheme}://***@{host}{port}"
    return f"{p.scheme}://{host}{port}"


def validate_proxy(url: str) -> str:
    """Проверяет и нормализует URL прокси. Иначе ValueError с текстом для человека."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Адрес прокси пустой.")
    try:
        p = urlparse(raw)
    except Exception as e:  # noqa: BLE001
        raise ValueError("Не понял адрес прокси.") from e
    if p.scheme not in ("socks5", "socks5h", "http", "https"):
        raise ValueError(
            "Прокси должен начинаться с socks5h://, socks5://, http:// или https:// "
            "(пример: socks5h://логин:пароль@хост:порт)."
        )
    if not p.hostname:
        raise ValueError("В адресе прокси нет хоста.")
    if p.port is None:
        raise ValueError("В адресе прокси нет порта.")
    return raw
