"""Capture README screenshots (needs Playwright + a local Chrome, and both servers running).

    python -m scripts.take_screenshots --report output/<run_id>/report.html
"""
from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent.parent / "docs" / "screenshots"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True, help="path to an applied run's report.html")
    parser.add_argument("--api", default="http://localhost:8800")
    parser.add_argument("--crm", default="http://localhost:8700")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    report_url = Path(args.report).resolve().as_uri()

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})

        page.goto(report_url)
        page.click("button[data-f=UPDATE]")
        page.screenshot(path=str(OUT / "01_run_report.png"), full_page=True,
                        clip={"x": 0, "y": 0, "width": 1280, "height": 1250})
        page.click("button[data-f=INVALID]")
        page.locator("h2", has_text="Rows").scroll_into_view_if_needed()
        page.screenshot(path=str(OUT / "02_invalid_rows.png"), full_page=False)

        for url, name in ((f"{args.api}/docs", "03_engine_api_docs.png"), (f"{args.crm}/docs", "04_mock_crm_docs.png")):
            page.goto(url, wait_until="networkidle")
            page.wait_for_selector(".opblock", timeout=20_000)
            page.screenshot(path=str(OUT / name), full_page=False)
        browser.close()
    print(f"Screenshots saved to {OUT}")


if __name__ == "__main__":
    main()
