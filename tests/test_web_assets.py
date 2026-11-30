"""Regression: a renamed control must never reuse a cached old wallet script."""
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from bingo.config import Settings
from bingo.server import create_app
from bingo.web_assets import ASSETS


class AssetRevisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.web = self.root / "web"
        self.web.mkdir()
        self.template = '<button id="withdraw-button">Withdraw</button>' + ''.join(
            f'<script src="/static/{name}"></script>' for name in ASSETS)
        (self.web / "index.html").write_text(self.template, encoding="utf-8")
        for name in ASSETS:
            (self.web / name).write_text("initial asset " + name, encoding="utf-8")
        self.root_patch = patch("bingo.server.ROOT", self.root)
        self.assets_patch = patch("bingo.web_assets.ROOT", self.root)
        self.root_patch.start()
        self.assets_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.addCleanup(self.assets_patch.stop)
        self.client = TestClient(create_app(Settings(database_path=str(self.root / "test.db"))))
        self.addCleanup(self.client.close)

    def urls(self, response):
        return re.findall(r'"(/static/[^"?]+\?v=[0-9a-f]{16})"', response.text)

    def test_script_update_gets_new_cache_urls_for_all_coupled_assets(self):
        first = self.client.get("/")
        old_urls = self.urls(first)
        self.assertEqual(len(old_urls), len(ASSETS))
        old_wallet = next(url for url in old_urls if "/wallet.js?" in url)
        self.assertEqual(self.client.get(old_wallet).headers["Cache-Control"], "no-cache")
        (self.web / "wallet.js").write_text("updated wallet handles withdraw-button", encoding="utf-8")
        second = self.client.get("/", headers={"Cache-Control": "no-cache"})
        new_urls = self.urls(second)
        self.assertEqual(second.headers["Cache-Control"], "no-cache")
        self.assertTrue(set(old_urls).isdisjoint(new_urls))
        self.assertEqual(len({url.split("?v=")[1] for url in new_urls}), 1)
        wallet_url = next(url for url in new_urls if "/wallet.js?" in url)
        self.assertIn("handles withdraw-button", self.client.get(wallet_url).text)

    def test_markup_change_also_invalidates_cached_scripts(self):
        old_urls = self.urls(self.client.get("/"))
        (self.web / "index.html").write_text(self.template.replace("Withdraw", "Withdraw credits"), encoding="utf-8")
        self.assertTrue(set(old_urls).isdisjoint(self.urls(self.client.get("/"))))
