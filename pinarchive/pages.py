"""A static page of cards with filters, for "violations" and "older"."""

import html
import re
from collections import Counter
from pathlib import Path

PIN = "https://www.pinterest.com/pin/{}/"


def web_link(url, text):
    if not re.match(r"https?://", url or ""):
        return html.escape(text)
    return f'<a href="{html.escape(url)}" target="_blank" rel="noreferrer">{html.escape(text)}</a>'


def data_attributes(**values):
    return "".join(f' data-{key}="{html.escape(value)}"' for key, value in values.items())


def options(name, values, chosen=""):
    rows = "".join(
        f'<option value="{html.escape(value)}"{" selected" if value == chosen else ""}>'
        f"{html.escape(value)} ({count})</option>"
        for value, count in Counter(values).most_common()
    )
    label = name.capitalize()
    return f'<label>{label} <select name="{name}"><option value="">All</option>{rows}</select></label>'


def write(path, title, intro, filters, cards):
    """filters and cards are HTML. A filter hides the cards whose data-<name> is different."""
    Path(path).write_text(
        f"""<!DOCTYPE html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>{html.escape(title)}</title><style>
body{{margin:0 auto;max-width:1300px;padding:24px 16px;background:#282828;color:#ebdbb2;
font:15px/1.45 system-ui,sans-serif}} a{{color:#fabd2f}} small{{color:#bdae93}}
form{{display:flex;flex-wrap:wrap;gap:12px 20px;margin:16px 0}} select{{font:inherit;color:inherit;
background:#3c3836;border:1px solid #665c54;border-radius:6px;padding:4px 8px;max-width:100%}}
main{{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:16px}}
article{{border:1px solid #504945;border-radius:8px;padding:12px;overflow-wrap:anywhere}}
article[hidden]{{display:none}} h2{{font-size:16px;margin:10px 0 4px}} p{{margin:0 0 6px}}
.picture{{position:relative;height:240px;background:#1d2021;overflow:hidden}}
.picture span{{position:absolute;inset:0;display:grid;place-items:center;color:#bdae93}}
.picture img,.picture video{{position:absolute;width:100%;height:100%;object-fit:contain;
background:#1d2021}} .removed{{color:#fb4934}} .back{{color:#b8bb26}}</style>
<h1>{html.escape(title)}</h1>
<p>{html.escape(intro)}</p>
<form>{filters}</form><p role="status"></p><main>{"".join(cards)}</main><script>
const form = document.querySelector("form"), cards = [...document.querySelectorAll("article")];
function filter() {{
  const wanted = [...new FormData(form)].filter(([, value]) => value);
  for (const c of cards) c.hidden = !wanted.every(([key, value]) => c.dataset[key] === value);
  document.querySelector("[role=status]").textContent =
    `${{cards.filter(c => !c.hidden).length}} of ${{cards.length}} shown`;
}}
form.addEventListener("change", filter); filter();
</script></html>""",
        encoding="utf-8",
    )
