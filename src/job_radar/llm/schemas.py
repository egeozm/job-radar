"""Structured-output schemas for Claude (validated with Pydantic via `messages.parse`)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SubScores(BaseModel):
    skills: int = Field(
        description="0-100: required/preferred skills vs skills the CV demonstrates"
    )
    level: int = Field(description="0-100: expected experience level vs the candidate's level")
    role: int = Field(description="0-100: role function and domain vs the candidate's target roles")
    logistics: int = Field(
        description="0-100: location, relocation and work-mode fit (not language)"
    )


class JobAssessment(BaseModel):
    subscores: SubScores
    why: str = Field(description="One concrete sentence, max 25 words, in English")
    matched_skills: list[str] = Field(description="At most 8 short items, most important first")
    missing_skills: list[str] = Field(description="At most 8 short items, most important first")
    red_flags: list[str] = Field(description="At most 4 short items; empty if none")
    posting_language: Literal["en", "nl", "da", "es", "it", "fr", "sv", "de", "tr", "other"]
    required_languages: list[str] = Field(
        default_factory=list,  # default: assessments saved before this field existed
        description="Languages the job requires, as lowercase English names, e.g. ['english', 'dutch']",
    )
    level: Literal["intern", "junior", "medior", "senior", "unknown"]
    years_required: int | None = Field(
        description="Minimum years of experience required; null if not stated"
    )
    visa_sponsorship: Literal["offered", "not_offered", "not_mentioned"]
    work_mode: Literal["onsite", "hybrid", "remote", "unknown"]
    office_city: str | None = Field(
        default=None,
        description="City the job is based in for on-site/hybrid work, as written; null if fully remote or not stated",
    )
    role_family: Literal["ai_ml", "data", "software", "other"]


class Claim(BaseModel):
    claim: str = Field(description="A factual statement about the candidate made in the letter")
    cv_quote: str = Field(
        description="Exact excerpt (5-25 words) copied from the CV/profile supporting it"
    )


class CoverLetter(BaseModel):
    language: Literal["en", "tr"]
    greeting: str
    paragraphs: list[str] = Field(description="3-4 paragraphs, 250-350 words in total")
    closing: str = Field(
        description="Sign-off phrase only, e.g. 'Kind regards,' (name is added later)"
    )
    claims: list[Claim]
    cv_tips: list[str] = Field(description="3 short, truthful CV tailoring tips for this job")


class SameVacancy(BaseModel):
    evidence: str = Field(
        description="One sentence: the shared concrete detail, or what sets the ads apart"
    )
    same_vacancy: bool
    confident: bool = Field(description="false when the texts don't give enough to be sure")


class LanguageItem(BaseModel):
    language: str
    level: str = Field(
        description="CEFR level (A1-C2) or 'native', as stated or clearly implied by the CV"
    )


class ProfileDraft(BaseModel):
    name: str
    email: str | None
    phone: str | None
    location: str | None
    linkedin: str | None
    github: str | None
    website: str | None
    headline: str = Field(
        description="One-line professional headline, e.g. 'MSc Data Science student, ML & NLP'"
    )
    summary: str = Field(description="3-4 sentence factual summary of the candidate")
    skills: list[str] = Field(
        description="Technical skills/tools/methods explicitly in the CV, specific tokens"
    )
    languages: list[LanguageItem]
    education: list[str] = Field(
        description="One line per degree: degree, field, school, dates, notable details"
    )
    experience: list[str] = Field(
        description="One line per role: title, organisation, dates, key results"
    )
    projects: list[str] = Field(description="One line per project with tech and outcome")
    interests: list[str] = Field(description="Domains/topics the candidate shows interest in")
