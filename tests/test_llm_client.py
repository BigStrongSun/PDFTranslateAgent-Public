import unittest
from unittest import mock

from app.utils.llm_client import LLMConfig, LocalLLMClient


class LLMClientTests(unittest.TestCase):
    def test_normalize_base_url(self):
        cli = LocalLLMClient(LLMConfig(provider="openai", base_url="http://127.0.0.1:5000/v1/models"))
        self.assertEqual(cli.base_url, "http://127.0.0.1:5000/v1")

    def test_is_local_host_ranges(self):
        self.assertTrue(LocalLLMClient._is_local_host("localhost"))
        self.assertTrue(LocalLLMClient._is_local_host("127.0.0.1"))
        self.assertTrue(LocalLLMClient._is_local_host("::1"))
        self.assertTrue(LocalLLMClient._is_local_host("10.0.0.2"))
        self.assertTrue(LocalLLMClient._is_local_host("100.64.0.1"))
        self.assertTrue(LocalLLMClient._is_local_host("192.168.1.6"))
        self.assertTrue(LocalLLMClient._is_local_host("172.23.116.67"))
        self.assertFalse(LocalLLMClient._is_local_host("8.8.8.8"))
        self.assertFalse(LocalLLMClient._is_local_host("example.com"))

    def test_open_bypasses_proxy_for_local(self):
        cli = LocalLLMClient(LLMConfig(base_url="http://127.0.0.1:5000/v1"))
        req = mock.Mock()
        req.full_url = "http://127.0.0.1:5000/v1/models"

        fake_opener = mock.Mock()
        fake_opener.open.return_value = object()
        with mock.patch("urllib.request.build_opener", return_value=fake_opener) as patched_build:
            with mock.patch("urllib.request.urlopen") as patched_urlopen:
                _ = cli._open(req, timeout=10)
        patched_build.assert_called_once()
        fake_opener.open.assert_called_once_with(req, timeout=10)
        patched_urlopen.assert_not_called()

    def test_open_uses_default_urlopen_for_public(self):
        cli = LocalLLMClient(LLMConfig(base_url="https://api.example.com/v1"))
        req = mock.Mock()
        req.full_url = "https://api.example.com/v1/models"
        with mock.patch("urllib.request.build_opener") as patched_build:
            with mock.patch("urllib.request.urlopen", return_value=object()) as patched_urlopen:
                _ = cli._open(req, timeout=8)
        patched_build.assert_not_called()
        patched_urlopen.assert_called_once_with(req, timeout=8)


if __name__ == "__main__":
    unittest.main()
