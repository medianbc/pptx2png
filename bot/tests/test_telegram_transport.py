import unittest
from configparser import ConfigParser
from unittest.mock import patch

from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import GetMe
from aiohttp_socks import ProxyConnectionError

from bot.telegram_transport import create_telegram_session, read_telegram_proxy_url


class TelegramProxyConfigTests(unittest.TestCase):
    def test_direct_is_default(self):
        self.assertIsNone(read_telegram_proxy_url(ConfigParser()))
        self.assertIsNone(create_telegram_session(None))

    def test_proxy_reads_percent_encoded_credentials(self):
        config = ConfigParser()
        url = "socks5://user:pass%40word@example.com:1080"
        config.read_string(f"[Telegram]\nTELEGRAM_PROXY_MODE=proxy\nTELEGRAM_PROXY_URL={url}")
        self.assertEqual(read_telegram_proxy_url(config), url)

    def test_proxy_requires_valid_url(self):
        for url in ("", "https://example.com:7897", "http://example.com", "http://example.com:0"):
            with self.subTest(url=url):
                config = ConfigParser()
                config.read_dict({"Telegram": {"TELEGRAM_PROXY_MODE": "proxy", "TELEGRAM_PROXY_URL": url}})
                with self.assertRaisesRegex(ValueError, "TELEGRAM_PROXY_URL"):
                    read_telegram_proxy_url(config)


class TelegramProxySessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_proxy_failure_is_telegram_network_error(self):
        session = create_telegram_session("http://127.0.0.1:7897")
        self.addAsyncCleanup(session.close)
        with patch.object(AiohttpSession, "make_request", side_effect=ProxyConnectionError("private")):
            with self.assertRaisesRegex(TelegramNetworkError, "ProxyConnectionError") as error:
                await session.make_request(None, GetMe())
        self.assertNotIn("private", str(error.exception))
