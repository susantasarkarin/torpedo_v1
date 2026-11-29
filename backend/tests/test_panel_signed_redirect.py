"""Panel redirects carry an encrypted rid (the Panel rejects a plain one: "Invalid redirect token")."""
import base64
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from routers import traffic

SECRET = "ab" * 32


def _decrypt(token):
    data = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    return AESGCM(bytes.fromhex(SECRET)).decrypt(data[:12], data[12:], None).decode()


def test_panel_member_rid_encrypted_and_panel_added(monkeypatch):
    monkeypatch.setenv("REDIRECT_TOKEN_SECRET", SECRET)
    url = traffic._panel_signed_redirect(
        "https://panel.surveyfieldwork.com/api/surveys/redirect/terminate?rid=934073442234",
        {"panelId": "SFW7385715D4E"})
    q = parse_qs(urlparse(url).query)
    assert q["panel"] == ["SFW7385715D4E"]
    assert q["rid"][0] != "934073442234" and _decrypt(q["rid"][0]) == "934073442234"


def test_non_panel_traffic_unchanged(monkeypatch):
    monkeypatch.setenv("REDIRECT_TOKEN_SECRET", SECRET)
    url = "https://vendor.example/term?rid=v-1"
    assert traffic._panel_signed_redirect(url, {"panelId": ""}) == url
    assert traffic._panel_signed_redirect(url, {"params": {"panel": "{PANEL}"}}) == url
