from app.config import Settings

def test_trailing_slash_is_stripped_from_public_app_url():
    s = Settings(public_app_url="https://host.example.com/")
    assert s.public_app_url == "https://host.example.com"
    assert f"{s.public_app_url}/login" == "https://host.example.com/login"

def test_several_trailing_slashes_are_stripped():
    assert Settings(public_app_url="https://h.example.com///").public_app_url == "https://h.example.com"

def test_trailing_slash_is_stripped_from_the_redirect_uri():
    s = Settings(ms_redirect_uri="https://h.example.com/api/auth/microsoft/callback/")
    assert s.ms_redirect_uri == "https://h.example.com/api/auth/microsoft/callback"

def test_a_clean_url_is_untouched():
    assert Settings(public_app_url="https://h.example.com").public_app_url == "https://h.example.com"
