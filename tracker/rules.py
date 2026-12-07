"""Instant, free rules that run BEFORE any AI model.

1. prefilter(e)  -> a final answer for obvious emails (job alerts, newsletters, LinkedIn "application sent"),
                    or None to let the AI model decide.
2. postcheck(e,r) -> safety net after the AI model (e.g. a rejection that also says "thank you for applying").
"""
from __future__ import annotations

import re
from email.utils import parseaddr

# --- senders that only ever send job alerts / recommendations / marketing ---
ALERT_SENDERS = (
    "jobalerts-noreply@linkedin.com", "jobs-listings@linkedin.com", "news@linkedin.com",
    "alert@indeed.com", "jobalerts@indeed.com", "donotreply@jobalert.indeed.com", "noreply@jobalert.indeed.com",
    "alerts@ziprecruiter.com", "jobs@ziprecruiter.com", "noreply@glassdoor.com", "alerts@glassdoor.com",
    "jobs@monster.com", "alerts@dice.com", "jobs@simplyhired.com", "newsletter", "digest", "marketing",
)

NOT_JOB_SUBJECT = re.compile(
    r"job alert|jobs? (you may|you might|for you|picked for you|similar to)|recommended jobs?|top job picks|"
    r"\b\d+\+? new jobs?\b|new jobs? (matching|in |near )|is hiring\b|are hiring\b|apply now to|"
    r"\bwebinar\b|newsletter|% off\b|\bsale\b|your weekly|weekly digest|who viewed your profile|profile views?|"
    r"people are looking at|salary insights|update your (resume|profile)|complete your profile|"
    r"jobs? at companies|new opportunities for you|we found (new )?jobs",
    re.I)

# LinkedIn Easy Apply confirmation: "Your application was sent to Acme"
LINKEDIN_SENT = re.compile(r"^\s*(?:[\w\s,]+,\s*)?your application was sent to (?P<c>.+?)\s*$", re.I)

REJECTION = re.compile(
    r"not to (move|proceed) forward|not be (moving|proceeding) forward|will not be (moving|proceeding)|"
    r"(decided|chosen|elected) to (move forward|proceed|pursue|go forward) with (other|another|different) candidate|"
    r"move forward with (other|another) candidate|pursue other candidates|not been selected|were not selected|"
    r"was not selected|position has (been|now been) filled|unable to offer you|no longer (under consideration|being considered)|"
    r"regret to inform|not a (match|fit) for this (role|position)|we have decided not to",
    re.I)

CONFIRMATION_SUBJECT = re.compile(
    r"thank(s| you) for (applying|your application|your interest)|application (received|submitted|confirmation)|"
    r"we('ve| have)? received your application|your application (to|for|has been)",
    re.I)

ATS_WORDS = re.compile(
    r"\b(workday|greenhouse|lever|icims|ashby|smartrecruiters|taleo|jobvite|successfactors|workable|bamboohr|"
    r"no[- ]?reply|do[- ]?not[- ]?reply|notifications?|recruiting|recruitment|careers?|talent( acquisition)?|"
    r"hiring( team)?|hr|jobs?|team|people|ta)\b",
    re.I)


def _sender(e: dict) -> tuple[str, str]:
    name, addr = parseaddr(e.get("sender", ""))
    return name.strip().strip('"'), addr.lower()


def company_from_sender(e: dict) -> str | None:
    """'Amazon Recruiting <no-reply@amazon.com>' -> 'Amazon'. None when it is just an ATS / generic name."""
    name, _ = _sender(e)
    cleaned = re.sub(r"\s{2,}", " ", ATS_WORDS.sub(" ", name)).strip(" -|@·,.&")
    if len(cleaned) >= 2 and not re.search(r"linkedin|indeed|glassdoor|ziprecruiter", cleaned, re.I):
        return cleaned
    return None


def prefilter(e: dict) -> dict | None:
    subject = e.get("subject", "")
    _, addr = _sender(e)

    m = LINKEDIN_SENT.match(subject)
    if m and "linkedin" in addr:
        return {"category": "applied", "company": m.group("c").strip(), "role": None, "confidence": 0.95,
                "reason": "rule: LinkedIn 'application was sent' confirmation"}

    if any(s in addr for s in ALERT_SENDERS):
        return {"category": "not_job", "company": None, "role": None, "confidence": 0.99,
                "reason": f"rule: job-alert/marketing sender {addr}"}

    if NOT_JOB_SUBJECT.search(subject) and not CONFIRMATION_SUBJECT.search(subject):
        return {"category": "not_job", "company": None, "role": None, "confidence": 0.95,
                "reason": "rule: job alert / marketing subject"}
    return None


def postcheck(e: dict, r: dict) -> dict:
    """Fix the most common small-model mistakes with high-precision phrases."""
    text = f"{e.get('subject', '')}\n{(e.get('body') or '')[:4000]}"
    cat = r.get("category")

    # Rejections often start with "Thank you for applying..." -> models call them 'applied'
    if cat in ("applied", "screening", "other_job") and REJECTION.search(text):
        r = {**r, "category": "rejected", "reason": (r.get("reason", "") + " | rule: rejection wording").strip(" |")}

    # A clear confirmation the model dismissed as not_job
    if cat == "not_job" and CONFIRMATION_SUBJECT.search(e.get("subject", "")):
        company = r.get("company") or company_from_sender(e)
        if company:
            r = {**r, "category": "applied", "company": company, "confidence": max(r.get("confidence") or 0, 0.7),
                 "reason": "rule: application confirmation subject"}

    if r.get("category") != "not_job" and not r.get("company"):
        r = {**r, "company": company_from_sender(e)}
    return r
