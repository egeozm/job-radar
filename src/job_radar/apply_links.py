"""Pick the most direct application link for the ⚡ Quick apply button."""

from __future__ import annotations

from urllib.parse import urlparse

from .models import ApplyLink, Job, LinkKind

ATS_DOMAINS = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "recruitee.com",
    "workable.com",
    "myworkdayjobs.com",
    "myworkdaysite.com",
    "personio.de",
    "personio.com",
    "teamtailor.com",
    "bamboohr.com",
    "jobvite.com",
    "icims.com",
    "successfactors.com",
    "successfactors.eu",
    "taleo.net",
    "breezy.hr",
    "homerun.co",
    "join.com",
    "pinpointhq.com",
    "rippling.com",
    "eightfold.ai",
    "oraclecloud.com",
    "avature.net",
    "jobs.ashbyhq.com",
)

AGGREGATOR_DOMAINS = (
    "indeed.",
    "glassdoor.",
    "adzuna.",
    "jooble.",
    "kariyer.net",
    "arbetsformedlingen.se",
    "yenibiris.com",
    "secretcv.com",
    "eleman.net",
    "careerjet.",
    "monster.",
    "ziprecruiter.",
    "simplyhired.",
    "talent.com",
    "jobrapido.",
    "jobleads.",
    "bebee.",
    "jobsora.",
    "lensa.",
    "whatjobs.",
    "jobtome.",
    "nationalevacaturebank.nl",
    "werk.nl",
    "werkzoeken.nl",
    "jobbird.",
    "intermediair.nl",
    "stepstone.",
    "iamexpat.",
    "magnet.me",
    "youthall.com",
    "toptalent.co",
    "techcareer.net",
    "builtin.com",
    "wellfound.com",
    "efinancialcareers.",
    "expatica.",
    "undutchables.",
    "jobteaser.",
    "himalayas.app",
    "remoteok.",
    "weworkremotely.",
)

PRIORITY = {LinkKind.ATS_FORM: 0, LinkKind.COMPANY: 1, LinkKind.LINKEDIN: 2, LinkKind.AGGREGATOR: 3}


def classify_url(url: str) -> LinkKind:
    host = urlparse(url).netloc.lower()
    if "linkedin.com" in host:
        return LinkKind.LINKEDIN
    if any(d in host for d in ATS_DOMAINS):
        return LinkKind.ATS_FORM
    if any(d in host for d in AGGREGATOR_DOMAINS):
        return LinkKind.AGGREGATOR
    return LinkKind.COMPANY


def link_for(url: str, label: str = "") -> ApplyLink:
    kind = classify_url(url)
    if not label:
        label = {
            LinkKind.ATS_FORM: "Company form",
            LinkKind.COMPANY: "Company site",
            LinkKind.LINKEDIN: "LinkedIn",
            LinkKind.AGGREGATOR: urlparse(url).netloc.removeprefix("www."),
        }[kind]
    return ApplyLink(url=url, kind=kind, label=label)


def merge_links(*groups: list[ApplyLink]) -> list[ApplyLink]:
    seen: set[str] = set()
    out: list[ApplyLink] = []
    for group in groups:
        for link in group:
            if link.url and link.url not in seen:
                seen.add(link.url)
                out.append(link)
    return sorted(out, key=lambda link: PRIORITY[link.kind])


def best_apply_link(job: Job) -> ApplyLink:
    if job.apply_links:
        return sorted(job.apply_links, key=lambda link: PRIORITY[link.kind])[0]
    return link_for(job.url)


BUTTON_HINT = {
    LinkKind.ATS_FORM: "company form",
    LinkKind.COMPANY: "company site",
    LinkKind.LINKEDIN: "LinkedIn",
    LinkKind.AGGREGATOR: "job board",
}
