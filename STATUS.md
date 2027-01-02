# Status

**faultbed 0.1.2 is on [PyPI](https://pypi.org/project/faultbed/). Alpha: it works and is tested, and the API may still change before 1.0.** Active development is paused as of 2026-12-08; what is open is waiting on other people.

## What works

Every part of the [design goals](docs/design-goals.md) is built and tested: the deterministic runtime, simulated infrastructure with seeded faults, invariants, Hypothesis search with shrinking and replay, the pytest plugin, the CLI, the HTML report, the lint, and the LLM and tool boundary. Measured against the targets, every one is met except shrinking, which is met for decisions and not for raw choices ([benchmarks.md](docs/benchmarks.md)).

CI runs lint, mypy and the test suite on Linux and Windows with Python 3.12 and 3.13, plus slow, wall-clock and determinism jobs. Releases are published from a tag by `.github/workflows/release.yml` through PyPI trusted publishing, then checked by installing the wheel into a fresh environment and running the README quickstart.

The website, https://aditya-khetawat.github.io/faultbed/, is one static page in `site/` ([ADR-0011](docs/adr/0011-project-website.md)). Its numbers are copied from `docs/benchmarks.md` by hand, so the two are updated together.

## Bug reports in real code

7 repositories hunted, 3 reports submitted, **1 confirmed by a maintainer** (taskiq). Every campaign, including those that found nothing, is in [bug-reports/LOG.md](bug-reports/LOG.md).

| Report | Submitted | State |
|---|---|---|
| taskiq-1: `InMemoryBroker.wait_all()` returns while retries still run | 2026-12-08, [comment on taskiq#643](https://github.com/taskiq-python/taskiq/pull/643#issuecomment-7517706779) | **confirmed** 2026-12-13: a maintainer [fixed it](https://github.com/taskiq-python/taskiq/pull/643#issuecomment-7680513028) in #643 with regression tests; the PR is not merged yet |
| procrastinate-1: a one-shot worker with `concurrency > 1` leaves lock-sharing jobs in `todo` | 2026-12-08, [procrastinate#1701](https://github.com/procrastinate-org/procrastinate/issues/1701) | reproduced on PostgreSQL by another user (2026-12-10); fix opened as [procrastinate#1703](https://github.com/procrastinate-org/procrastinate/pull/1703), checked by two other users (2026-12-11 and 2026-12-27); not yet confirmed by a maintainer |
| lnbits-1 | 2026-12-08, reported privately | waiting on maintainers |

## Next

1. Wait for maintainers on procrastinate#1703 (CI needs a maintainer's approval) and for taskiq#643 to merge. The taskiq finding is confirmed, so [the blog draft](drafts/blog-post.md) can be updated and published.

Known limits are listed in [limitations.md](docs/limitations.md); ideas outside the design goals in [ideas.md](docs/ideas.md).

## Lessons

- **A benchmark is only as honest as the machine is idle.** The first full run overlapped with test runs and was discarded.
- **Check a release from the built wheel in a fresh environment**, not the checkout. That check caught an sdist shipping files it should not have.
- **A check can pass vacuously.** Make each invariant fail on purpose before trusting a clean campaign.
- **Run the campaign again with the fix applied.** A first procrastinate fix still failed 17 of 3,000 runs; the patched campaign is what caught it.
- **Search for duplicates before reporting.** One finding was a known bug, and another overlaps an open PR.

The full development history is in the git log and [CHANGELOG.md](CHANGELOG.md).
