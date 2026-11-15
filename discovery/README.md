# Brand discovery

`discover_brand.js` renders the target site you pass on the command line in headless Chromium (Playwright) and extracts brand evidence from the real rendered page: logo candidates, computed colors and CSS color variables, fonts, verbatim headline/tagline text (tone evidence) and program/course/service listings (home page plus up to 5 same-site program pages).

The target URL comes only from the command line. The script has no default site. Run it from the project root with an absolute http(s) URL:

    npx playwright --version                                  # sanity check
    node discovery/discover_brand.js https://<target-site>    # optional: --headed --timeout 60000

Without a URL argument, or with one that is not an absolute http(s) URL, the script prints its usage text and exits non-zero before it launches a browser or sends a request.

If Chromium is missing: `npx playwright install chromium`.

Outputs: the script prints the extracted brand and program data as JSON on stdout, with status lines on stderr, and writes the screenshot to `discovery/output/homepage.png`. Other artifacts go to `discovery/output/` (viewport.png, page.html, text.txt, network.json, logo/). Exit code 0 = ok, 2 = login_required / blocked / empty / parked_or_placeholder, 1 = error.

Nothing is invented. Every value carries evidence; `tone` stays null until a human or the LLM writes it from `tone_evidence`. If `status` is not `ok`, role fields are null, `programs` is empty and `usable` is false. In that case send the assets manually: logo (SVG preferred, or PNG), brand hex colors, font names, and the program list.
