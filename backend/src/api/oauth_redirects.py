"""URL helpers for returning from the X OAuth callback."""

from urllib.parse import quote, urljoin


def frontend_redirect_url(frontend_base_url: str, query: str) -> str:
    """Build an OAuth completion URL from the configured dashboard base URL."""
    return urljoin(f"{frontend_base_url.rstrip('/')}/", f"?{query}")


def oauth_error_redirect_url(frontend_base_url: str, error: str) -> str:
    """Build a safe, bounded OAuth error redirect for the dashboard."""
    return frontend_redirect_url(frontend_base_url, f"oauth_error={quote(error[:160])}")
