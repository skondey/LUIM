import asyncio
import json
from playwright.async_api import async_playwright

async def discover_brand():
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await p.new_page()
        
        try:
            print("Navigating to desertdiamondinc.com...")
            await page.goto("https://desertdiamondinc.com", wait_until="networkidle", timeout=30000)
            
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
            
            # Save brand data
            with open("discovery/brand.json", "w") as f:
                json.dump(brand_data, f, indent=2)
            
            # Save programs data
            with open("discovery/programs.json", "w") as f:
                json.dump({"programs": programs_data}, f, indent=2)
            
            print(f"✓ Brand data extracted: {len(brand_data)} fields")
            print(f"✓ Programs found: {len(programs_data)}")
            print(f"✓ Screenshot saved: discovery/homepage.png")
            print(f"✓ Data saved: brand.json, programs.json")
            
            return True
            
        except Exception as e:
            print(f"✗ Error: {str(e)}")
            return False
        finally:
            await browser.close()

if __name__ == "__main__":
    asyncio.run(discover_brand())
