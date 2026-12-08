# ADR-0011: the project website

- **Status:** Accepted (a decision taken under the delegation of 2026-12-05: it adds a page about the library and changes nothing in it)
- **Date:** 2026-12-08

## Context

faultbed had a README and a PyPI page, but no page that shows what a failure looks like before someone installs it. The owner asked for a landing page and for it to be hosted on GitHub Pages.

## Decision

- **One static page in `site/`**, deployed by `.github/workflows/pages.yml` on every push to `main` that touches `site/` or the workflow. It is served at https://aditya-khetawat.github.io/faultbed/. The workflow's actions are pinned to commit SHAs, like the release workflow.
- **No build step, no framework, no tracking.** Plain HTML, CSS and JavaScript, with the design kit's files copied into `site/assets/` and pruned to the ones the page uses. Icons and scripts are local files; the two fonts (Instrument Sans and DM Mono) come from Google Fonts, the page's only request to another host.
- **Only measured or shipped facts.** Every number on the page comes from `docs/benchmarks.md`, and every UI mock shows a real run: the quickstart's double charge, its replay command and decision, and the planted bugs. The bug reports appear only as "filed", with none confirmed, and the private report only as "one more was made privately".
- **The mark** is a decision diamond on a lane, running into a failure cursor with a ring. These are the shapes the HTML failure report uses for a seeded decision and for the failure point. It is drawn as a one-colour mask, so it takes the page's accent colour, and the favicon is the same mark in lime on the page's dark green.
- **`project.urls.Homepage`** in `pyproject.toml` points at the website. PyPI shows the change at the next release.

## Consequences

- The site is not part of the package: `site/` is not in the sdist or the wheel, and the Python CI does not test it.
- Changing a number in `docs/benchmarks.md` does not update the page; the page has to be edited by hand.
