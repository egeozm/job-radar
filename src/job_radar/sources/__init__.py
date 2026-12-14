"""Registry of all job sources."""

from __future__ import annotations

from .apis import AdzunaSource, GoogleJobsSource, JoobleSource, KariyerApifySource
from .ats import ATSSource
from .base import Source, SourceContext, SourceResult, run_source
from .jobspy_src import JobSpySource
from .linkedin import LinkedInSource
from .platsbanken import PlatsbankenSource

# Per-source time budget in seconds (a source that runs over is stopped; the run continues).
TIMEOUTS = {
    "ats": 300,
    "linkedin": 600,
    "indeed": 480,
    "glassdoor": 240,
    "adzuna": 300,
    "jooble": 300,
    "google_jobs": 120,
    "kariyer_apify": 420,
    "platsbanken": 120,
}


def build_sources() -> list[Source]:
    return [
        ATSSource(),
        LinkedInSource(),
        JobSpySource("indeed"),
        JobSpySource("glassdoor"),
        AdzunaSource(),
        JoobleSource(),
        GoogleJobsSource(),
        KariyerApifySource(),
        PlatsbankenSource(),
    ]


__all__ = ["Source", "SourceContext", "SourceResult", "TIMEOUTS", "build_sources", "run_source"]
