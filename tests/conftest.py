from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from job_radar.config import LanguageSkill, Profile, load_settings
from job_radar.db import DB
from job_radar.llm.schemas import JobAssessment, SubScores
from job_radar.models import ApplyLink, Job, LinkKind

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 14, 8, 0, tzinfo=UTC)

ENGLISH_DESC = (
    "We are looking for a junior machine learning engineer to join our applied ML team in Amsterdam. "
    "You will build and deploy models with Python and PyTorch, write clean SQL, and work with Docker "
    "on our training pipelines. This role suits graduates with 0-2 years of experience who enjoy NLP "
    "and want to grow quickly in an English-speaking, international team."
)
ENGLISH_DESC_NO_YEARS = (
    "We are looking for a machine learning engineer to join our applied ML team in Amsterdam. You will "
    "build and deploy models with Python and PyTorch, write clean SQL, and work with Docker on training "
    "pipelines in an English-speaking, international team that ships models to production every week."
)
DUTCH_DESC = (
    "Wij zoeken een enthousiaste junior data scientist die ons team in Utrecht komt versterken. Je werkt "
    "aan uitdagende projecten met Python en machine learning, en je krijgt veel ruimte om te groeien binnen "
    "onze organisatie. Wat bieden wij? Een goed salaris, flexibele werktijden en een leuk team."
)
DANISH_DESC = (
    "Vi søger en engageret junior data scientist til vores team i Aarhus. Du kommer til at arbejde med "
    "spændende projekter inden for maskinlæring og dataanalyse, og du får gode muligheder for at udvikle dig "
    "både fagligt og personligt. Vi tilbyder en attraktiv løn, fleksible arbejdstider og dygtige kolleger."
)
TURKISH_DESC = (
    "Ekibimize katılacak junior yazılım mühendisi arıyoruz. Python ve makine öğrenmesi konularında bilgili, "
    "takım çalışmasına yatkın, yeni teknolojileri öğrenmeye istekli adaylar başvurabilir. Yeni mezunlar da "
    "değerlendirilecektir. İzmir ofisimizde hibrit çalışma imkânı sunuyoruz."
)
TURKISH_DESC_ISTANBUL = TURKISH_DESC.replace("İzmir", "İstanbul")


@pytest.fixture
def settings():
    return load_settings(ROOT)


@pytest.fixture
def profile():
    return Profile(
        name="Test Candidate",
        email="test.candidate@example.com",
        headline="MSc Data Science student",
        skills=["Python", "PyTorch", "SQL", "scikit-learn", "Docker", "NLP"],
        languages=[
            LanguageSkill(language="English", level="C1"),
            LanguageSkill(language="Turkish", level="native"),
        ],
        needs_sponsorship_nl=True,
        dream_companies=["Dreamco"],
        cv_text=(
            "Test Candidate\nMSc Data Science, Example University (2025-2027)\n"
            "Built a transformer-based sentiment classifier in PyTorch reaching 91% F1 on Turkish tweets.\n"
            "Data Analyst Intern at Example BV: automated SQL reporting pipelines, saving 6 hours per week.\n"
            "Skills: Python, PyTorch, SQL, scikit-learn, Docker"
        ),
    )


@pytest.fixture
def db():
    database = DB(":memory:")
    yield database
    database.close()


def make_job(**kw) -> Job:
    base = dict(
        source="greenhouse",
        source_id="acme:1",
        title="Machine Learning Intern",
        company="Acme",
        location="Amsterdam, Netherlands",
        url="https://job-boards.greenhouse.io/acme/jobs/1",
        description=ENGLISH_DESC,
        posted_at=NOW - timedelta(hours=5),
        apply_links=[
            ApplyLink(
                url="https://job-boards.greenhouse.io/acme/jobs/1",
                kind=LinkKind.ATS_FORM,
                label="Greenhouse",
            )
        ],
    )
    base.update(kw)
    return Job(**base)


def make_assessment(**kw) -> JobAssessment:
    base = dict(
        subscores=SubScores(skills=85, level=90, role=90, logistics=80),
        why="Strong Python/PyTorch match for a junior ML role.",
        matched_skills=["Python", "PyTorch"],
        missing_skills=["Kubernetes"],
        red_flags=[],
        posting_language="en",
        dutch_required=False,
        turkish_required=False,
        level="intern",
        years_required=None,
        visa_sponsorship="not_mentioned",
        work_mode="hybrid",
        role_family="ai_ml",
    )
    base.update(kw)
    return JobAssessment(**base)
