import json, re
from playwright.sync_api import sync_playwright
out = {}
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(user_agent="regscraper (contact@ingroenergy.com)")
    for name, url in [("tatapower_regfiles", "https://www.tatapower.com/regulatory/Regulatory-Files"),
                      ("tatapower_regulatory", "https://www.tatapower.com/regulatory")]:
        try:
            pg.goto(url, timeout=60000, wait_until="domcontentloaded")
            try:
                pg.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            open(f"probes/_licensees/{name}_rendered.html", "w").write(pg.content())
            links = pg.eval_on_selector_all("a[href]", "els => els.map(e => [e.href, e.innerText.trim().slice(0,120)])")
            out[name] = {"final": pg.url, "links": len(links),
                         "pdf": [l for l in links if re.search(r"\.pdf|/content/dam/", l[0], re.I) and not l[0].endswith(".svg")][:400]}
        except Exception as e:
            out[name] = {"error": str(e)[:300]}
    b.close()
json.dump(out, open("probes/_licensees/tatapower_rendered.json", "w"), indent=1)
print({k: (v.get("links"), len(v.get("pdf", [])), v.get("error")) for k, v in out.items()})
