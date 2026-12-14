"""Free (no-AI) rules: country resolution, title/level/language/experience filters, dedupe, pre-rank."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from langdetect import DetectorFactory, LangDetectException, detect_langs
from rapidfuzz import fuzz

from .apply_links import PRIORITY, merge_links
from .config import CountryRules, Profile, Settings
from .models import Country, Job
from .textutil import fold, norm_company, norm_title

DetectorFactory.seed = 0  # deterministic language detection

OUTSIDE = "location outside your countries"

ATS_SOURCES = {
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "recruitee",
    "workable",
    "workday",
}
LEVEL_WORDS = re.compile(
    r"\b(junior|jr|graduate|grad|intern|internship|trainee|entry|starter|yeni mezun|new grad)\b"
)
REMOTE_WORDS = re.compile(
    r"\b(remote|fully remote|uzaktan|evden calis\w*|work from home|wfh|home office|anywhere in turkey)\b"
)


_ISO_END = re.compile(r",\s*([A-Z]{2})$")


def _places(names: list[str]) -> re.Pattern[str] | None:
    if not names:
        return None
    return re.compile(r"\b(" + "|".join(re.escape(fold(x)) for x in names) + r")\b")


def in_onsite_city(rules: CountryRules, *texts: str | None) -> bool:
    """True if the country has no city limit, or one of the texts names an allowed city."""
    pattern = _places(rules.onsite_cities)
    return pattern is None or any(pattern.search(fold(t)) for t in texts if t)


@dataclass
class Candidate:
    job: Job
    title_norm: str = ""
    company_norm: str = ""
    role_family: str | None = None
    lang: str | None = None
    prerank: float = 0.0
    ind_sponsor: bool | None = None
    dream: bool = False
    notes: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, job: Job) -> Candidate:
        return cls(
            job=job, title_norm=norm_title(job.title), company_norm=norm_company(job.company)
        )


# ---------------------------------------------------------------------------
# Language, required local language, years of experience


def detect_language(text: str) -> str | None:
    sample = text[:4000]
    if len(sample) < 200:
        return None
    try:
        best = detect_langs(sample)[0]
    except LangDetectException:
        return None
    if best.prob < 0.55:
        return None
    # Short Dutch is often read as Afrikaans, and Danish as Norwegian.
    return {"af": "nl", "no": "da"}.get(best.lang, best.lang)


_NEGATIONS = (
    r"\b(plus|bonus|nice to have|nice-to-have|advantage|not required|not necessary|not a must|no need|"
    r"not needed|preferred|preferably|beneficial|asset|helpful|appreciated|welcome|willing to learn|"
    r"learn LANG|optional|is a pro|no LANG|without LANG|don.t need|do not need)\b"
)
_REQUIRED = (
    r"(fluent|fluency|native|proficient|proficiency|excellent|good|strong|perfect|full professional)\s+"
    r"(?:(?:command|knowledge|skills?)\s+(?:of|in)\s+)?(?:in\s+)?(?:the\s+)?(?:both\s+)?(?:\w+\s+(?:and|&)\s+)?LANG"
    r"(?!\s+(?:company|companies|presence|market\w*|brand\w*|roots|team\w*|scale|start|client\w*|customer\w*|culture|food))",
    r"LANG\s+(?:and\s+english\s+)?(?:language\s+)?(?:is|are)\s+(?:required|mandatory|a must|essential|necessary)",
    r"(?:speak|speaking|spoken|written|verbal|write|read)\s+(?:and\s+\w+\s+)?LANG",
    r"LANG[\s-]speaking",
    r"(?:command|mastery)\s+of\s+(?:the\s+)?LANG",
    r"LANG\s+(?:language\s+)?(?:skills|proficiency|fluency)\s+(?:are\s+|is\s+)?(?:required|essential|a must|needed)",
    r"\b(?:c1|c2|b2)\b[^.]{0,25}\bLANG\b|\bLANG\b[^.]{0,25}\b(?:c1|c2|b2)\b",
    r"(?:both|in)\s+LANG\s+(?:and|&)\s+english|english\s+(?:and|&)\s+LANG",
)
# language -> (how it calls itself, extra patterns in that language)
_LOCAL = {
    "dutch": (r"nederlands\w*", [r"nederlandse taal|vloeiend nederlands|nederlands en engels"]),
    "danish": (r"dansk\w*", [r"flydende dansk|dansk og engelsk|dansk i skrift og tale"]),
    "spanish": (r"espanol|español|castellano", []),
    "catalan": (r"catal[aà]", []),
    "italian": (r"italiano|italiana", []),
    "french": (r"fran[cç]ais\w*", []),
    "swedish": (r"svenska", [r"flytande svenska|svenska och engelska|svenska i tal och skrift"]),
    "german": (r"deutsch\w*", [r"flie[sß]+end\w* deutsch"]),
}


def _language_patterns(lang: str) -> tuple[re.Pattern, re.Pattern, list[re.Pattern]]:
    own, extra = _LOCAL[lang]
    flags = re.IGNORECASE
    return (
        re.compile(rf"[^.\n;•!?]*\b(?:{lang}|{own})\b[^.\n;•!?]*", flags),
        re.compile(_NEGATIONS.replace("LANG", lang), flags),
        [re.compile(p.replace("LANG", lang), flags) for p in (*_REQUIRED, *extra)],
    )


_LANGUAGE_RULES = {lang: _language_patterns(lang) for lang in _LOCAL}


def language_required(text: str, lang: str) -> bool:
    """True when an (English) posting clearly requires `lang` (a key of _LOCAL);
    "Dutch is a plus" does not count."""
    sentence_re, negations, required = _LANGUAGE_RULES[lang]
    for m in sentence_re.finditer(text or ""):
        sentence = m.group(0)
        if negations.search(sentence):
            continue
        if any(p.search(sentence) for p in required):
            return True
    return False


_EN_YEARS = re.compile(
    r"(?:(?:at least|minimum(?: of)?|min\.?|over|more than)\s+)?(\d{1,2})\s*(?:\+|plus)?\s*"
    r"(?:(?:-|–|to)\s*(\d{1,2})\s*\+?\s*)?(?:years?|yrs?)(?:['’]s?)?\s+(?:of\s+)?(?:[\w-]+\s+){0,4}?"
    r"(?:experience|ervaring)",
    re.IGNORECASE,
)
_TR_YEARS = re.compile(
    r"(?:en az|minimum|asgari)?\s*(\d{1,2})\s*\+?\s*(?:(?:-|–)\s*(\d{1,2})\s*)?y[ıi]l(?:l[ıi]k)?\s+"
    r"(?:[\wçğıöşü]+\s+){0,3}?(?:deneyim|tecr[üu]be)",
    re.IGNORECASE,
)
_SOFT = re.compile(
    r"\b(plus|preferred|nice to have|advantage|bonus|tercih|avantaj)\b", re.IGNORECASE
)


def min_years_required(text: str) -> int | None:
    """Smallest 'N years of experience' the posting asks for (ignores 'is a plus' mentions)."""
    lows: list[int] = []
    for pattern in (_EN_YEARS, _TR_YEARS):
        for m in pattern.finditer(text or ""):
            window = re.split(r"[.;\n]", text[m.end() : m.end() + 60], maxsplit=1)[0]  # same clause
            if _SOFT.search(window):
                continue
            low = int(m.group(1))
            if m.group(2):
                low = min(low, int(m.group(2)))
            if low <= 15:
                lows.append(low)
    return min(lows) if lows else None


# ---------------------------------------------------------------------------
# Rules compiled from settings + profile


class Rules:
    def __init__(self, settings: Settings, profile: Profile):
        self.settings = settings
        self.role_patterns = {
            r.name: [re.compile(p) for p in r.title_patterns] for r in settings.roles
        }
        self.global_excludes = [re.compile(p) for p in settings.exclude_title_patterns]
        self.country_excludes = {
            c: [re.compile(p) for p in rules.exclude_title_patterns]
            for c, rules in settings.countries.items()
        }
        self.place_patterns = {
            c: re.compile(
                r"\b("
                + "|".join(re.escape(fold(x)) for x in rules.cities + rules.country_aliases)
                + r")\b"
            )
            for c, rules in settings.countries.items()
        }
        self.must_match = {
            c: [re.compile(p) for p in rules.title_must_match]
            for c, rules in settings.countries.items()
        }
        self.city_patterns = {c: _places(r.cities) for c, r in settings.countries.items()}
        self.remote_regions = {
            c: p for c, r in settings.countries.items() if (p := _places(r.remote_regions))
        }
        self.avoid = {norm_company(x) for x in profile.avoid_companies}
        self.dream = {norm_company(x) for x in profile.dream_companies}
        self.skills = sorted({fold(s) for s in profile.skills if len(s.strip()) >= 2})

    # -- country ------------------------------------------------------------

    def resolve_country(self, job: Job) -> Country | None:
        if job.country in self.settings.countries:
            return job.country
        for text in [job.location, *(job.extra.get("location_hints") or [])]:
            folded = fold(text)
            if not folded:
                continue
            for country, pattern in self.place_patterns.items():
                if pattern.search(folded):
                    return country
        iso = _ISO_END.search(job.location.strip())  # "Vimercate, LOM, IT"
        if iso and iso.group(1) in self.settings.countries:
            return Country(iso.group(1))
        search_country = job.extra.get("search_country")
        if search_country and not fold(job.location):
            return Country(search_country)
        where = fold(" ".join([job.location, *(job.extra.get("location_hints") or [])]))
        if job.remote or REMOTE_WORDS.search(where) or "home based" in where:
            for country, pattern in self.remote_regions.items():
                if pattern.search(where):
                    job.remote = True
                    return country
        return None

    def role_family(self, title_norm: str) -> str | None:
        for name, patterns in self.role_patterns.items():
            if any(p.search(title_norm) for p in patterns):
                return name
        return None

    # -- free filters ---------------------------------------------------------

    def prefilter(self, cand: Candidate, now: datetime) -> str | None:
        """Cheap checks on list data. Returns a drop reason or None."""
        job = cand.job
        country = self.resolve_country(job)
        if country is None and not job.extra.get("location_pending"):
            return OUTSIDE
        job.country = country
        cand.role_family = self.role_family(cand.title_norm)
        if not cand.role_family:
            return "title is not a target role"
        for pattern in self.global_excludes:
            m = pattern.search(cand.title_norm)
            if m:
                return f"title excluded ('{m.group(0)}')"
        if country:
            for pattern in self.country_excludes[country]:
                m = pattern.search(cand.title_norm)
                if m:
                    return f"title excluded for {country.value} ('{m.group(0)}')"
            must = self.must_match[country]
            if must and not any(p.search(cand.title_norm) for p in must):
                return self.settings.countries[country].title_must_match_reason
        hint = job.extra.get("level_hint")
        if hint == "senior":
            return "board labels it mid/senior level"
        if country and hint == "intern" and "intern" not in self.settings.countries[country].levels:
            return f"internships not wanted in {country.value}"
        age = job.age_hours(now)
        if age is not None and age > self.settings.thresholds.max_age_days * 24:
            return "posted too long ago"
        if cand.company_norm in self.avoid:
            return "company on your avoid list"
        cand.dream = cand.company_norm in self.dream or bool(job.extra.get("dream"))
        return None

    def content_filter(self, cand: Candidate) -> str | None:
        """Checks that need the full description (after enrichment)."""
        job = cand.job
        if job.country is None:
            job.country = self.resolve_country(job)
            if job.country is None:
                return OUTSIDE
        rules = self.settings.countries[job.country]
        hint = job.extra.get("level_hint")
        if hint == "senior":
            return "board labels it mid/senior level"
        if hint == "intern" and "intern" not in rules.levels:
            return f"internships not wanted in {job.country.value}"
        cand.lang = detect_language(job.description)
        if cand.lang and cand.lang not in rules.languages:
            return f"posting in '{cand.lang}' (wanted: {', '.join(rules.languages)})"
        for lang in _LOCAL:
            if lang not in self.settings.known_languages and language_required(
                job.description, lang
            ):
                return f"requires {lang.title()}"
        years = min_years_required(job.description)
        if years is not None and years > rules.max_years:
            return f"asks for {years}+ years of experience"
        return self.location_rule(job, rules)

    def location_rule(self, job: Job, rules: CountryRules) -> str | None:
        """Where on-site work is limited to some cities: drop jobs clearly based elsewhere and not
        remote. Jobs whose city is unclear go on to Claude, whose reading decides in the gate."""
        if not rules.onsite_cities or job.remote:
            return None
        where = " ".join([job.location, *(job.extra.get("location_hints") or [])])
        if in_onsite_city(rules, where):
            return None
        if REMOTE_WORDS.search(fold(f"{where} {job.title} {job.description}")):
            return None  # may be remote: Claude checks
        named = self.city_patterns[job.country]
        m = named.search(fold(where)) if named else None
        if m:
            return f"on-site in {m.group(0).title()} (only {', '.join(rules.onsite_cities[:1])} or remote)"
        return None

    # -- ranking ------------------------------------------------------------

    def prerank(self, cand: Candidate, now: datetime) -> float:
        job = cand.job
        text = fold(f"{job.title} {job.description[:6000]}")
        hits = sum(
            1 for s in self.skills if re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", text)
        )
        score = float(min(hits, 12))
        if LEVEL_WORDS.search(cand.title_norm):
            score += 3
        elif LEVEL_WORDS.search(text):
            score += 1
        age = job.age_hours(now)
        if age is not None:
            score += 2 if age < 24 else 1 if age < 72 else 0
        if cand.dream:
            score += 3
        if job.source in ATS_SOURCES:
            score += 1
        if len(job.description) < 300:
            score -= 2
        cand.prerank = score
        return score


# ---------------------------------------------------------------------------
# Dedupe


def _richness(c: Candidate) -> tuple[int, int, int]:
    best = min((PRIORITY[link.kind] for link in c.job.apply_links), default=9)
    return (1 if c.job.source in ATS_SOURCES else 0, -best, len(c.job.description))


def same_title(a: str, b: str) -> bool:
    return a == b or fuzz.token_sort_ratio(a, b) >= 93


def dedupe_batch(
    cands: list[Candidate],
) -> tuple[list[Candidate], list[tuple[Candidate, Candidate]]]:
    """Merge the same job seen on several sources. Returns (kept, [(duplicate, kept_one)])."""
    groups: dict[tuple[str, str | None], list[Candidate]] = defaultdict(list)
    for c in cands:
        groups[(c.company_norm, c.job.country.value if c.job.country else None)].append(c)
    kept: list[Candidate] = []
    dups: list[tuple[Candidate, Candidate]] = []
    for items in groups.values():
        clusters: list[Candidate] = []
        for c in sorted(items, key=_richness, reverse=True):
            match = next((k for k in clusters if same_title(k.title_norm, c.title_norm)), None)
            if match is None:
                clusters.append(c)
                continue
            match.job.apply_links = merge_links(match.job.apply_links, c.job.apply_links)
            if not match.job.posted_at and c.job.posted_at:
                match.job.posted_at = c.job.posted_at
            dups.append((c, match))
        kept += clusters
    return kept, dups
