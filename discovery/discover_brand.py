import asyncio
import json
import sys
from urllib.parse import urlsplit

USAGE = "usage: python discovery/discover_brand.py <url>\n  url: absolute http or https URL to render (required, first argument)"


def validate_url(raw: str) -> str | None:
    """Return ``raw`` when it is an absolute http(s) URL with a host, otherwise None."""
    if any(ch.isspace() or ord(ch) < 0x20 for ch in raw):
        return None
    try:
        parts = urlsplit(raw)
        _ = parts.port  # raises ValueError for a malformed port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return raw


async def discover_brand(url: str):
    # Imported here, after the URL check in __main__, so a usage error never loads Playwright.
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()

        try:
            print(f"Navigating to {url}...", file=sys.stderr)
            await page.goto(url, wait_until="networkidle", timeout=30000)

            # Wait for JavaScript to render
            await page.wait_for_timeout(3000)

            # Extract brand information
            brand_data = await page.evaluate("""() => {
                const computedStyles = window.getComputedStyle(document.body);
                return {
                    colors: {
                        primary: computedStyles.getPropertyValue('--primary-color') || null,
                        secondary: computedStyles.getPropertyValue('--secondary-color') || null,
                        background: computedStyles.backgroundColor,
                        text: computedStyles.color
                    },
                    fonts: {
                        body: computedStyles.fontFamily,
                        headings: document.querySelector('h1, h2, h3')?.computedStyleMap?.().get('font-family')?.toString() || null
                    },
                    logo: document.querySelector('img[alt*="logo" i], img[src*="logo" i], .logo img')?.src || null,
                    title: document.title,
                    description: document.querySelector('meta[name="description"]')?.content || null
                };
            }""")

            # Extract program list
            programs_data = await page.evaluate("""() => {
                const programs = [];
                // Look for common course/program list selectors
                const programElements = document.querySelectorAll(
                    '[class*="course"], [class*="program"], [class*="series"], ' +
                    'article, .card, [data-program], [data-course]'
                );

                programElements.forEach(el => {
                    const title = el.querySelector('h1, h2, h3, h4, [class*="title"]')?.textContent?.trim();
                    const description = el.querySelector('p, [class*="desc"]')?.textContent?.trim();
                    if (title && title.length < 100) {
                        programs.push({ title, description: description?.substring(0, 200) || null });
                    }
                });

                return programs;
            }""")

            # Take a screenshot
            await page.screenshot(path="discovery/homepage.png", full_page=True)

            # The extracted data goes to stdout. This script writes no brand or program file.
            print(json.dumps({"brand": brand_data, "programs": programs_data}, indent=2, ensure_ascii=False))

            print(f"✓ Brand data extracted: {len(brand_data)} fields", file=sys.stderr)
            print(f"✓ Programs found: {len(programs_data)}", file=sys.stderr)
            print("✓ Screenshot saved: discovery/homepage.png", file=sys.stderr)

            return True

        except Exception as e:
            print(f"✗ Error: {str(e)}", file=sys.stderr)
            return False
        finally:
            await browser.close()

if __name__ == "__main__":
    if len(sys.argv) != 2 or validate_url(sys.argv[1]) is None:
        print(USAGE, file=sys.stderr)
        sys.exit(2)
    asyncio.run(discover_brand(sys.argv[1]))
