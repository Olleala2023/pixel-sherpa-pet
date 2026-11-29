"""keystore: маска и проверка URL прокси."""
import pytest

from brain import keystore


@pytest.mark.parametrize(
    "url,hint",
    [
        ("socks5h://user:pass@100.1.2.3:10808", "socks5h://***@100.1.2.3:10808"),
        ("socks5://host:1080", "socks5://host:1080"),
        ("http://a:b@proxy.example:8080", "http://***@proxy.example:8080"),
        (None, None),
        ("", None),
    ],
)
def test_mask_proxy(url, hint):
    assert keystore.mask_proxy(url) == hint


def test_validate_proxy_ok():
    assert keystore.validate_proxy("  socks5h://u:p@1.2.3.4:10808 ") == "socks5h://u:p@1.2.3.4:10808"


@pytest.mark.parametrize("bad", ["", "ftp://x:1", "socks5h://onlyhost", "not-url", "socks5h://:1080"])
def test_validate_proxy_bad(bad):
    with pytest.raises(ValueError):
        keystore.validate_proxy(bad)


def test_proxy_roundtrip(fake_keystore):
    assert keystore.get_proxy() is None
    keystore.set_proxy("socks5h://u:p@1.1.1.1:1")
    assert keystore.get_proxy() == "socks5h://u:p@1.1.1.1:1"
    keystore.delete_proxy()
    assert keystore.get_proxy() is None
