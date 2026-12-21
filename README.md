# tower_jobs

A job list for pharma, biotech and healthcare roles, refreshed every morning.

- `scrape.py` reads the company job boards in `boards.json`, keeps US postings from the
  last 14 days that fit `profile.md`, scores each new one once, and writes `data/jobs.json`.
- `index.html` is the page. Every filter lives on the page; saved, applied and hidden jobs
  are kept in the browser.
- `.github/workflows/scrape.yml` runs it daily at 11:15 UTC and publishes to GitHub Pages.
  Press "Run workflow" on the Actions tab to run it now.

To add a company, add its board to `boards.json`.
