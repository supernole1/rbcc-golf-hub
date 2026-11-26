"""
Diagnostic: capture what HTML appears after clicking a team name in Blue flight.
Saves snapshots so we can see the scorecard element structure.
"""
import asyncio
from playwright.async_api import async_playwright

WIDGET_URL = "https://www.golfgenius.com/leagues/12437492516591258004/widgets/tournament_results?shared=false"
SPEC_ID = "12437492840592853476"

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.set_extra_http_headers({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"})

        print("Loading widget page...")
        await page.goto(WIDGET_URL, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(2000)

        # Click Blue flight
        blue_link = await page.query_selector(f"a.expand-tournament[data-tournament-spec-id='{SPEC_ID}']")
        if not blue_link:
            blue_link = await page.query_selector("a.expand-tournament")
        if blue_link:
            name = (await blue_link.inner_text()).strip()
            print(f"Clicking flight: {name}")
            await blue_link.click()
            await page.wait_for_selector("tr.aggregate-row", timeout=10000)
            await page.wait_for_timeout(1000)
        else:
            print("No flight link found!")

        # Save HTML before clicking a team
        html_before = await page.content()
        with open("explore_before_click.html", "w", encoding="utf-8") as f:
            f.write(html_before)
        print("Saved explore_before_click.html")

        # Print all elements/classes present before click
        summary = await page.evaluate("""
            () => {
                const counts = {};
                document.querySelectorAll('*').forEach(el => {
                    const cls = el.className;
                    if (typeof cls === 'string' && cls.trim()) {
                        cls.trim().split(/\s+/).forEach(c => {
                            counts[c] = (counts[c] || 0) + 1;
                        });
                    }
                });
                // Sort by count desc, take top 40
                return Object.entries(counts).sort((a,b)=>b[1]-a[1]).slice(0,40);
            }
        """)
        print("\nTop CSS classes in DOM before click:")
        for cls, count in summary:
            print(f"  {count:4d}  .{cls}")

        # Click the visible team-name link (inside .player div) for the first team
        first_link = await page.query_selector("div.player a.open-aggregate-details")
        if first_link:
            href = await first_link.get_attribute("href")
            print(f"\nClicking .player a.open-aggregate-details: {href}")
            await first_link.click()
            await page.wait_for_timeout(3000)
        else:
            print("No .player a.open-aggregate-details link found!")

        # Save HTML after clicking
        html_after = await page.content()
        with open("explore_after_click.html", "w", encoding="utf-8") as f:
            f.write(html_after)
        print("Saved explore_after_click.html")

        # What new elements appeared?
        new_classes = await page.evaluate("""
            () => {
                const counts = {};
                document.querySelectorAll('*').forEach(el => {
                    const cls = el.className;
                    if (typeof cls === 'string' && cls.trim()) {
                        cls.trim().split(/\s+/).forEach(c => {
                            counts[c] = (counts[c] || 0) + 1;
                        });
                    }
                });
                return Object.entries(counts).sort((a,b)=>b[1]-a[1]).slice(0,40);
            }
        """)
        print("\nTop CSS classes in DOM after click:")
        for cls, count in new_classes:
            print(f"  {count:4d}  .{cls}")

        # Look for any scorecard-like content
        scorecard_check = await page.evaluate("""
            () => {
                const results = {};
                // Check for common scorecard patterns
                const selectors = [
                    'table.detail_table', '.detail_table',
                    'tr.net-line', 'span.score_box',
                    '.scorecard', '.score-card',
                    'td.hole1', 'td[class*="hole"]',
                    '.expanded', '.open', '.active',
                    '[style*="display: block"]', '[style*="display:block"]'
                ];
                for (const sel of selectors) {
                    const els = document.querySelectorAll(sel);
                    if (els.length > 0) results[sel] = els.length;
                }
                return results;
            }
        """)
        print("\nScorecard elements found after click:")
        if scorecard_check:
            for sel, count in scorecard_check.items():
                print(f"  {count}  {sel}")
        else:
            print("  (none of the expected selectors matched)")

        # Look at what the first aggregate-row's sibling/child structure looks like
        structure = await page.evaluate("""
            () => {
                const row = document.querySelector('tr.aggregate-row');
                if (!row) return 'no aggregate-row';
                const parent = row.parentElement;
                const children = Array.from(parent.children).slice(0, 10);
                return children.map(c => ({
                    tag: c.tagName,
                    cls: c.className,
                    id: c.id,
                    visible: c.offsetParent !== null,
                    html_preview: c.outerHTML.slice(0, 100)
                }));
            }
        """)
        print("\nSiblings of first aggregate-row (first 10):")
        for el in structure:
            print(f"  <{el['tag']} class='{el['cls']}' id='{el['id']}' visible={el['visible']}> {el['html_preview'][:80]}")

        await browser.close()
        print("\nDone — check explore_before_click.html and explore_after_click.html")

asyncio.run(main())
