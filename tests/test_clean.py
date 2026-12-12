from meridian.clean import clean_text, normalise_title, safe_url


def test_clean_strips_tags_and_entities():
    assert clean_text("<p>Fed &amp; ECB <b>hold</b></p>") == "Fed & ECB hold"


def test_clean_limit():
    assert len(clean_text("x" * 50, limit=10)) == 10


def test_safe_url_blocks_scripts():
    assert safe_url("javascript:alert(1)") is None
    assert safe_url("data:text/html,hi") is None
    assert safe_url("//no-scheme.example") is None
    assert safe_url(" https://example.com/a ") == "https://example.com/a"


def test_normalise_title():
    assert normalise_title("  Fed  Holds Rates ") == normalise_title("fed holds rates")


def test_safe_url_empty():
    from meridian.clean import safe_url
    assert safe_url(None) is None and safe_url("") is None
