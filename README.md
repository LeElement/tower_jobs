# tower_jobs

A job list for pharma, biotech and healthcare roles, refreshed every morning.

- `scrape.py` reads the company job boards in `boards.json`, keeps US postings from the
  last 14 days that fit `profile.md`, scores each new one once, and writes `data/jobs.json`.
- `index.html` is the page. Every filter lives on the page; saved, applied and hidden jobs
  are kept in the browser.
- A Raspberry Pi runs `run.sh` every day at 8am (`tower-jobs.timer`) and pushes the results.
  GitHub's servers can't do the scrape themselves: Workday, which hosts most big pharma
  job boards, refuses them. `.github/workflows/scrape.yml` only publishes the page.

To add a company, add its board to `boards.json`.
