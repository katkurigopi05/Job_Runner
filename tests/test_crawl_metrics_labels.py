"""Test that crawl_metrics._row shows the real delay constants."""

from unittest.mock import patch


def test_row_shared_host_shows_2s():
    """Shared host should show MIN_SHARED_API_DELAY_SECONDS."""
    with (
        patch("scripts.crawl_metrics.MIN_SHARED_API_DELAY_SECONDS", 2.0),
        patch("scripts.crawl_metrics.MIN_DELAY_SECONDS", 5.0),
    ):
        from scripts.crawl_metrics import _row

        line = _row("boards-api.greenhouse.io", 10, 20.0, 100.0, True)
        assert "  2s" in line


def test_row_company_host_shows_5s():
    """Non-shared host should show MIN_DELAY_SECONDS."""
    with (
        patch("scripts.crawl_metrics.MIN_SHARED_API_DELAY_SECONDS", 2.0),
        patch("scripts.crawl_metrics.MIN_DELAY_SECONDS", 5.0),
    ):
        from scripts.crawl_metrics import _row

        line = _row("acme.com", 10, 50.0, 100.0, False)
        assert "  5s" in line


def test_row_shared_follows_constant_change():
    """When MIN_SHARED_API_DELAY_SECONDS changes, the label follows."""
    with (
        patch("scripts.crawl_metrics.MIN_SHARED_API_DELAY_SECONDS", 3.0),
        patch("scripts.crawl_metrics.MIN_DELAY_SECONDS", 5.0),
    ):
        from scripts.crawl_metrics import _row

        line = _row("boards-api.greenhouse.io", 10, 30.0, 100.0, True)
        assert "  3s" in line


def test_row_company_follows_constant_change():
    """When MIN_DELAY_SECONDS changes, the label follows."""
    with (
        patch("scripts.crawl_metrics.MIN_SHARED_API_DELAY_SECONDS", 2.0),
        patch("scripts.crawl_metrics.MIN_DELAY_SECONDS", 10.0),
    ):
        from scripts.crawl_metrics import _row

        line = _row("acme.com", 10, 50.0, 100.0, False)
        assert " 10s" in line
