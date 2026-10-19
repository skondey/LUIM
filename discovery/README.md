# Brand discovery (Phase 0, Requirement 25)

`discover_brand.js` renders https://desertdiamondinc.com in headless Chromium (Playwright) and extracts brand evidence from the real rendered page: logo candidates, computed colors and CSS color variables, fonts, verbatim headline/tagline text (tone evidence) and program/course/service listings (home page plus up to 5 same-site program pages).

Run from the project root:

    npx playwright --version          # sanity check
    node discovery/discover_brand.js  # optional: [url] --headed --timeout 60000

If Chromium is missing: `npx playwright install chromium`.

Outputs: `discovery/brand.json`, `discovery/programs.json`, and `discovery/output/` (homepage.png, viewport.png, page.html, text.txt, network.json, logo/). Exit code 0 = ok, 2 = login_required / blocked / empty / parked_or_placeholder, 1 = error.

Nothing is invented. Every value carries evidence; `tone` stays null until a human or the LLM writes it from `tone_evidence`. If `status` is not `ok`, role fields are null, `programs` is empty and `usable` is false. In that case send the assets manually: logo (SVG preferred, or PNG), brand hex colors, font names, and the program list.
