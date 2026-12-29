"""Separate print worker, one queue and one consumer. Broker carries no quote data."""

import os

from celery import Celery
from playwright.sync_api import sync_playwright

app = Celery("quotation_print", broker=os.getenv("CELERY_BROKER_URL"))
app.conf.update(
    task_default_queue="print",
    worker_prefetch_multiplier=1,
    worker_concurrency=1,
    task_ignore_result=True,
    beat_schedule={
        "print": {
            "task": "quotation.drain",
            "schedule": 5.0,
            "options": {"queue": "print", "expires": 10},
        }
    },
)


def chromium(html: str, footer: str) -> bytes:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(offline=True, java_script_enabled=False)
            page.set_content(html)
            page.evaluate("document.fonts.ready")
            if page.evaluate("Array.from(document.images).some(i=>!i.naturalWidth)"):
                raise ValueError("Logo unavailable")
            return page.pdf(
                format="A4",
                prefer_css_page_size=True,
                display_header_footer=True,
                print_background=True,
                header_template="<span></span>",
                footer_template=footer,
                margin={"top": "30mm", "right": "11mm", "bottom": "22mm", "left": "11mm"},
            )
        finally:
            browser.close()


@app.task(name="quotation.drain")
def drain() -> None:
    from yihe_api.auth.router import session_factory
    from yihe_api.main import app as api
    from yihe_api.quotations.print_data import process

    assert api
    with session_factory().begin() as db:
        process(db, chromium)
