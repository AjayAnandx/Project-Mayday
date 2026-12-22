"""Render mayday-overview.html to a PDF and the architecture diagram to a PNG (Playwright Chromium)."""
from pathlib import Path

from playwright.sync_api import sync_playwright

here = Path(__file__).resolve().parent
src = (here / "mayday-overview.html").as_uri()

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    page.goto(src, wait_until="load")
    page.pdf(path=str(here / "Mayday-Architecture-Overview.pdf"), prefer_css_page_size=True, print_background=True)

    # the diagram alone on a clean page (inside the PDF page it is clipped to the page frame)
    svg = page.locator("#diagram svg").evaluate("e => e.outerHTML")
    shot = browser.new_page(viewport={"width": 1640, "height": 1000}, device_scale_factor=2)
    shot.set_content(
        '<body style="margin:0;background:#050505"><div id="d" style="padding:28px 20px 20px;width:1600px">'
        '<div style="font:700 26px Segoe UI,Arial;color:#fff;margin:0 0 18px 20px">Mayday '
        '<span style="color:#22c55e">architecture</span></div>' + svg + "</div></body>")
    shot.locator("#d").screenshot(path=str(here / "Mayday-Architecture.png"))
    browser.close()
print("ok")
