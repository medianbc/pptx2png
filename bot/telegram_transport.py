"""Configure the aiogram session used for Telegram API and file requests."""

from configparser import ConfigParser
from urllib.parse import urlsplit

from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError


def read_telegram_proxy_url(config: ConfigParser) -> str | None:
    mode = config.get("Telegram", "TELEGRAM_PROXY_MODE", fallback="direct").strip()
    if mode == "direct":
        return None
    if mode != "proxy":
        raise ValueError("TELEGRAM_PROXY_MODE: укажите direct или proxy")

    url = config.get("Telegram", "TELEGRAM_PROXY_URL", raw=True, fallback="").strip()
    if not url:
        raise ValueError("В режиме proxy задайте TELEGRAM_PROXY_URL")
    try:
        proxy = urlsplit(url)
        if (
            proxy.scheme in {"http", "socks4", "socks5"}
            and proxy.hostname
            and proxy.port is not None
            and proxy.port > 0
            and proxy.path in {"", "/"}
            and not proxy.query
            and not proxy.fragment
            and (proxy.username is None or proxy.password is not None)
            and not any(character.isspace() or ord(character) < 32 for character in url)
        ):
            return url
    except ValueError:
        pass
    raise ValueError(
        "TELEGRAM_PROXY_URL: укажите http://, socks4:// или socks5:// с хостом и портом"
    )


class TelegramProxySession(AiohttpSession):
    async def make_request(self, bot, method, timeout=None):
        try:
            return await super().make_request(bot, method, timeout=timeout)
        except (ProxyConnectionError, ProxyError, ProxyTimeoutError) as exc:
            raise TelegramNetworkError(
                method=method, message=f"Ошибка соединения с прокси ({type(exc).__name__})"
            ) from None


def create_telegram_session(proxy_url: str | None) -> AiohttpSession | None:
    if proxy_url is None:
        return None
    return TelegramProxySession(proxy=proxy_url)
