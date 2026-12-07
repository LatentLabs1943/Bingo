"""Keep the page and its coupled scripts on the same browser-cache revision."""
import hashlib

from .config import ROOT

ASSETS = ("theme.js", "app.js", "admin.js", "wallet.js", "pages.js", "style.css")


def index_html():
    web = ROOT / "web"
    template = (web / "index.html").read_text(encoding="utf-8")
    digest = hashlib.sha256(template.encode("utf-8"))
    for name in ASSETS:
        digest.update(name.encode("utf-8") + b"\0" + (web / name).read_bytes())
    revision = digest.hexdigest()[:16]
    for name in ASSETS:
        template = template.replace(f'"/static/{name}"', f'"/static/{name}?v={revision}"')
    return template
