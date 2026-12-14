"""Settings (config/settings.yaml), employers (config/companies.yaml), profile and secrets."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .models import Country

# ---------------------------------------------------------------------------
# Paths


def project_root() -> Path:
    env = os.environ.get("JOB_RADAR_HOME")
    if env:
        return Path(env).expanduser().resolve()
    cur = Path.cwd().resolve()
    for p in [cur, *cur.parents]:
        if (p / "config" / "settings.yaml").exists():
            return p
    return cur


# ---------------------------------------------------------------------------
# Settings


class LinkedInSearch(BaseModel):
    location: str
    remote_only: bool = False  # LinkedIn's "Remote" workplace filter (f_WT=2)
    experience_levels: list[int] | None = None  # default: the country's linkedin_experience_levels
    require: str = ""  # boolean words ANDed with the role keywords, e.g. 'graduate OR trainee'


class CountryRules(BaseModel):
    languages: list[str]  # posting languages to keep (ISO 639-1)
    levels: list[str]  # allowed levels after Claude's assessment
    max_years: int = 2
    letter_language: str = "en"  # "en" or "auto" (= posting language)
    exclude_title_patterns: list[str] = Field(default_factory=list)
    title_must_match: list[str] = Field(default_factory=list)  # empty = no requirement
    title_must_match_reason: str = "title lacks a required word"
    # Empty = any city. Otherwise on-site/hybrid jobs only in these cities; elsewhere remote only.
    onsite_cities: list[str] = Field(default_factory=list)
    # Remote jobs whose location names only one of these regions count for this country.
    remote_regions: list[str] = Field(default_factory=list)
    cities: list[str] = Field(default_factory=list)
    country_aliases: list[str] = Field(default_factory=list)
    level_terms: list[str] = Field(default_factory=list)
    linkedin_location: str
    linkedin_searches: list[LinkedInSearch] = Field(default_factory=list)  # default: location only
    linkedin_experience_levels: list[int] = Field(default_factory=lambda: [2])
    indeed_country: str
    indeed_location: str = ""
    indeed_level_terms: bool = (
        True  # False: search role titles only, without "junior"/"intern" words
    )
    google_location: str
    google_gl: str
    google_level_query: str = "junior"
    jooble_location: str
    adzuna_country: str | None = None


class RoleFamily(BaseModel):
    name: str
    label: str
    title_patterns: list[str]
    search_terms_en: list[str]
    search_terms_tr: list[str] = Field(default_factory=list)
    google_query: str


class Thresholds(BaseModel):
    top: int = 75
    digest: int = 60
    max_scored_per_run: int = 40
    max_letters_per_run: int = 8
    max_age_days: int = 14
    max_detail_fetches: int = 60


class Weights(BaseModel):
    skills: float = 0.40
    level: float = 0.25
    role: float = 0.20
    logistics: float = 0.15
    not_sponsor_penalty: int = 15
    dream_company_bonus: int = 5
    fresh_bonus: int = 3
    fresh_hours: int = 24


class ModelPrice(BaseModel):
    """USD per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float


class LLMSettings(BaseModel):
    score_model: str = "claude-opus-5-5"
    score_effort: str = "low"
    letter_model: str = "claude-opus-5-5"
    letter_effort: str = "medium"
    monthly_budget_usd: float = 40.0
    letters_stop_at: float = 0.85  # fraction of the budget after which letters pause
    concurrency: int = 4
    refusal_fallbacks: bool = True
    prices: dict[str, ModelPrice] = Field(default_factory=dict)


class SourceSettings(BaseModel):
    model_config = ConfigDict(extra="allow")
    enabled: bool = True

    def opt(self, key: str, default: Any = None) -> Any:
        return (self.model_extra or {}).get(key, default)


class NotifySettings(BaseModel):
    summary: str = "always"  # "always" or "on_change"
    timezone: str = "Europe/Amsterdam"
    max_digest_items: int = 15


class Settings(BaseModel):
    countries: dict[Country, CountryRules]
    roles: list[RoleFamily]
    exclude_title_patterns: list[str] = Field(default_factory=list)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    weights: Weights = Field(default_factory=Weights)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    sources: dict[str, SourceSettings] = Field(default_factory=dict)
    notify: NotifySettings = Field(default_factory=NotifySettings)
    # Languages you speak: jobs that require any other language are dropped.
    known_languages: list[str] = Field(default_factory=lambda: ["english"])
    letters_enabled: bool = True  # False: no cover letters and no ✍️ buttons
    lookback_margin_hours: int = 2
    first_run_lookback_hours: int = 48
    prune_after_days: int = 45

    def source(self, name: str) -> SourceSettings:
        return self.sources.get(name) or SourceSettings(enabled=False)


def load_settings(root: Path | None = None) -> Settings:
    root = root or project_root()
    data = yaml.safe_load((root / "config" / "settings.yaml").read_text(encoding="utf-8"))
    return Settings.model_validate(data)


# ---------------------------------------------------------------------------
# Employers


class WorkdayBoard(BaseModel):
    host: str  # e.g. philips.wd3.myworkdayjobs.com
    tenant: str  # e.g. philips
    site: str  # e.g. jobs-and-careers


class Company(BaseModel):
    name: str
    countries: list[Country] = Field(default_factory=list)
    careers_url: str | None = None
    ats: str | None = (
        None  # greenhouse|lever|lever_eu|ashby|smartrecruiters|recruitee|workable|workday
    )
    slug: str | None = None
    workday: WorkdayBoard | None = None
    dream: bool = False
    search: list[str] = Field(default_factory=list)  # Workday only: keyword searches


def load_companies(root: Path | None = None) -> list[Company]:
    root = root or project_root()
    path = root / "config" / "companies.yaml"
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [Company.model_validate(c) for c in data.get("companies", [])]


COMPANIES_HEADER = """\
# Employers whose own career pages are searched every run.
# `job-radar discover-ats` fills in `ats` + `slug` (or `workday`) for entries that lack them.
# Supported ATS: greenhouse, lever, lever_eu, ashby, smartrecruiters, recruitee, workable, workday.
# Set `dream: true` to give a company a small score bonus.
"""


def save_companies(companies: list[Company], root: Path | None = None) -> Path:
    root = root or project_root()
    path = root / "config" / "companies.yaml"
    rows = [c.model_dump(exclude_none=True, exclude_defaults=True, mode="json") for c in companies]
    for row, c in zip(rows, companies, strict=True):
        row["name"] = c.name  # always keep the name first
        row.setdefault("countries", [str(x) for x in c.countries])
    ordered = [{"name": r.pop("name"), **r} for r in rows]
    body = yaml.safe_dump({"companies": ordered}, sort_keys=False, allow_unicode=True, width=120)
    path.write_text(COMPANIES_HEADER + body, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Profile


class LanguageSkill(BaseModel):
    language: str
    level: str  # CEFR (A1..C2) or "native"


class Profile(BaseModel):
    name: str = ""
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    linkedin: str | None = None
    github: str | None = None
    website: str | None = None
    headline: str = ""
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    languages: list[LanguageSkill] = Field(default_factory=list)
    education: list[str] = Field(default_factory=list)
    experience: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    needs_sponsorship_nl: bool | None = None
    # Countries where you need a work permit: matches there show whether the job sponsors one.
    needs_permit_in: list[Country] = Field(default_factory=list)
    preferred_cities: dict[str, list[str]] = Field(default_factory=dict)
    open_to_relocation: bool = True
    internship_availability: str | None = None
    junior_start_date: str | None = None
    dream_companies: list[str] = Field(default_factory=list)
    avoid_companies: list[str] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    letter_tone: str | None = None
    cv_text: str = ""

    def as_prompt_block(self) -> str:
        """Stable text rendering for prompts (deterministic so prompt caching works)."""
        # needs_permit_in only adds a flag to messages; left out so it cannot change scores.
        data = self.model_dump(exclude={"cv_text", "needs_permit_in"}, exclude_none=True)
        body = yaml.safe_dump(data, sort_keys=True, allow_unicode=True, width=120)
        return f"<candidate_profile>\n{body}</candidate_profile>\n\n<cv>\n{self.cv_text.strip()}\n</cv>"


def profile_path(root: Path | None = None) -> Path:
    return (root or project_root()) / "profile" / "profile.yaml"


def load_profile(root: Path | None = None) -> Profile:
    """Profile from $PROFILE_YAML (GitHub Actions secret) or profile/profile.yaml."""
    raw = os.environ.get("PROFILE_YAML", "").strip()
    if not raw:
        path = profile_path(root)
        if not path.exists():
            raise FileNotFoundError(
                f"No profile found at {path}. Run `job-radar init --cv <your-cv.pdf>` first."
            )
        raw = path.read_text(encoding="utf-8")
    return Profile.model_validate(yaml.safe_load(raw) or {})


# ---------------------------------------------------------------------------
# Secrets


class Secrets(BaseModel):
    anthropic_api_key: str | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    adzuna_app_id: str | None = None
    adzuna_app_key: str | None = None
    jooble_key_nl: str | None = None
    jooble_key_tr: str | None = None
    jooble_key_dk: str | None = None
    jooble_key_es: str | None = None
    jooble_key_it: str | None = None
    jooble_key_be: str | None = None
    jooble_key_se: str | None = None
    serpapi_key: str | None = None
    apify_token: str | None = None

    @classmethod
    def from_env(cls) -> Secrets:
        def get(name: str) -> str | None:
            v = os.environ.get(name, "").strip()
            return v or None

        return cls(**{field: get(field.upper()) for field in cls.model_fields})

    def jooble_key(self, country: Country) -> str | None:
        return getattr(self, f"jooble_key_{country.value.lower()}", None)
