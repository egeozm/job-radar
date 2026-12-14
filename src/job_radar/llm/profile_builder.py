"""`job-radar init`: CV (PDF/text) -> profile/profile.yaml, drafted by Claude for you to review."""

from __future__ import annotations

from pathlib import Path

import yaml
from pypdf import PdfReader

from ..config import Profile
from .client import Claude
from .schemas import ProfileDraft

PROMPTS = Path(__file__).parent / "prompts"

HEADER = """\
# Your Job Radar profile. Drafted from your CV by Claude: please review every field.
# Scoring and cover letters use ONLY this file + the CV text at the bottom (cv_text), so keep it truthful.
#
# Fields only you can answer are marked REVIEW:
#   needs_sponsorship_nl      true if you need a Dutch work permit / IND sponsor (e.g. kennismigrant)
#   needs_sponsorship_dk      true if you need a Danish work permit (Danish jobs are then flagged)
#   preferred_cities          cities you'd like, per country (others still count, slightly lower)
#   internship_availability   e.g. "Feb–Jul 2027, 6 months" (used in NL internship letters)
#   junior_start_date         e.g. "September 2027"
#   dream_companies           small score bonus; avoid_companies are never sent
#
# After editing, run `job-radar sync-profile` so GitHub Actions uses the new version.
"""


def read_cv(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        reader = PdfReader(str(path))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    else:
        text = path.read_text(encoding="utf-8")
    text = "\n".join(line.rstrip() for line in text.splitlines())
    if len(text.strip()) < 200:
        raise ValueError(
            f"Could only extract {len(text.strip())} characters from {path.name}. "
            "If it is a scanned PDF, export a text-based PDF or save the CV as .txt/.md."
        )
    return text.strip()


async def draft_profile(claude: Claude, cv_text: str, model: str) -> ProfileDraft:
    return await claude.parse(
        purpose="profile",
        model=model,
        effort="medium",
        system=[{"type": "text", "text": (PROMPTS / "profile.md").read_text(encoding="utf-8")}],
        user=f"<cv>\n{cv_text}\n</cv>",
        schema=ProfileDraft,
        max_tokens=16000,
    )


class _Literal(str):
    pass


def _literal_representer(dumper: yaml.SafeDumper, data: _Literal) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data), style="|")


yaml.SafeDumper.add_representer(_Literal, _literal_representer)


def profile_yaml(draft: ProfileDraft, cv_text: str) -> str:
    profile = Profile(
        **draft.model_dump(exclude={"languages"}),
        languages=[{"language": x.language, "level": x.level} for x in draft.languages],
        needs_sponsorship_nl=None,
        needs_sponsorship_dk=None,
        preferred_cities={
            "NL": ["Amsterdam", "Rotterdam", "Utrecht", "Eindhoven", "The Hague"],
            "TR": ["Istanbul", "Ankara", "Izmir"],
        },
        letter_tone="warm, concise and specific",
        cv_text=cv_text,
    )
    data = profile.model_dump(mode="json")
    data["cv_text"] = _Literal(cv_text)
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)
    for key in (
        "needs_sponsorship_nl",
        "needs_sponsorship_dk",
        "preferred_cities",
        "internship_availability",
        "junior_start_date",
        "dream_companies",
    ):
        body = body.replace(f"\n{key}:", f"\n# REVIEW\n{key}:", 1)
    return HEADER + body
