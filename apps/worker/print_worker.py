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


PAGINATE = r"""// Chromium measures text after fonts load. All document values stay in text nodes.
() => {
    const root = document.querySelector("main[data-cont]");
    if (!root) return;
    const table = root.querySelector("table");
    const rows = Array.from(table.tBodies[0].rows);
    table.tBodies[0].replaceChildren();
    const closing = root.querySelector(".closing");
    closing.remove();
    const limit = 241 * 96 / 25.4; // A4 minus native margins and rounding reserve
    let sheet = document.createElement("div");
    sheet.style.display = "flow-root";
    sheet.append(...root.children);
    root.append(sheet);
    let body = table.tBodies[0];
    const fits = () => sheet.getBoundingClientRect().height <= limit;
    const next = () => {
        sheet = document.createElement("div");
        sheet.style.cssText = "break-before:page;display:flow-root";
        root.append(sheet);
        const copy = table.cloneNode(false);
        copy.append(table.querySelector("colgroup").cloneNode(true),
                    table.tHead.cloneNode(true));
        body = copy.createTBody();
        sheet.append(copy);
    };
    for (const row of rows) {
        body.append(row);
        if (fits()) continue;
        const rowHeight = row.getBoundingClientRect().height;
        const fullPage = limit - table.tHead.getBoundingClientRect().height - 2;
        const available = limit - sheet.getBoundingClientRect().height + rowHeight;
        // Only split a line taller than a fresh page. Use leftover space for its first part.
        const detailStart = row.querySelector(".spec").getBoundingClientRect().top
            - row.getBoundingClientRect().top;
        if (rowHeight <= fullPage || available < detailStart + 60) {
            row.remove();
            next();
            body.append(row);
            if (fits()) continue;
        }
        const number = row.cells[0].textContent;
        let part = row;
        let remaining = Array.from(row.querySelector(".spec").textContent);
        while (!fits()) {
            const spec = part.querySelector(".spec");
            let lo = 0, hi = remaining.length;
            while (lo < hi) {
                const mid = Math.ceil((lo+hi)/2);
                spec.textContent = remaining.slice(0,mid).join("");
                if (fits()) lo = mid;
                else hi = mid-1;
            }
            if (!lo) throw Error("Unprintable quote detail");
            let cut = lo;
            while (cut > lo * .8 && !/[\s,.;，。；]/u.test(remaining[cut-1])) cut--;
            if (cut <= lo * .8) cut = lo;
            spec.textContent = remaining.splice(0,cut).join("");
            if (!remaining.length) break;
            next();
            part = body.insertRow();
            part.insertCell().textContent = number;
            const detail = part.insertCell();
            detail.colSpan = 8;
            detail.style.textAlign = "left";
            detail.append(root.dataset.cont);
            const more = document.createElement("div");
            more.className = "spec";
            more.textContent = remaining.join("");
            detail.append(more);
        }
    }
    sheet.append(closing);
    if (fits()) return;
    closing.remove();
    const previous = body;
    const last = previous.rows.length > 1 ? previous.lastElementChild : null;
    next();
    if (last) body.append(last);
    sheet.append(closing);
    if (last && fits()) return;
    if (last) previous.append(last);
    sheet.firstElementChild.remove();
    const caption = document.createElement("h3");
    caption.textContent = root.dataset.summary + " · 1–" + (root.children.length-1);
    sheet.prepend(caption);
    if (!fits()) throw Error("Unprintable quote closing");
}"""


def chromium(html: str, footer: str) -> bytes:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(offline=True, java_script_enabled=False)
            page.set_content(html)
            page.evaluate("document.fonts.ready")
            if page.evaluate("Array.from(document.images).some(i=>!i.naturalWidth)"):
                raise ValueError("Logo unavailable")
            # Chromium repeats the native header even on short final pages.
            header = page.evaluate("""() => {
                const h = document.querySelector('header');
                if (!h) throw new Error('Missing document header');
                h.remove();
                return h.outerHTML;
            }""")
            page.evaluate(PAGINATE)
            style = """<style>header{display:flex;justify-content:space-between;
                font:11px/15px 'Noto Sans CJK SC';width:100%;margin:2mm 11mm;
                border-bottom:2px solid #222;overflow-wrap:anywhere}
                header div:last-child{text-align:right}
                strong{font-size:15px}img{max-height:30px;max-width:120px;display:block}
                </style>"""
            return page.pdf(
                format="A4",
                prefer_css_page_size=True,
                display_header_footer=True,
                print_background=True,
                header_template=style + header,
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
