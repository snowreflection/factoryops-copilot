"""Use an installed Playwright browser or a local Chrome/Edge without downloading."""

from playwright.sync_api import Error


def launch_browser(playwright):
    for channel in (None, "chrome", "msedge"):
        try:
            return playwright.chromium.launch(channel=channel, headless=True)
        except Error as exc:
            # A crash or launch policy failure is a real failure, not a missing binary.
            if "doesn't exist" not in str(exc) and "not found" not in str(exc):
                raise
    raise RuntimeError("Install Chromium with python -m playwright install chromium")
