"""Classify one email with the Claude API (forced tool call => always structured JSON)."""
from __future__ import annotations

import anthropic

SYSTEM = """You sort emails in a job seeker's inbox. For each email decide whether it is about a job \
application the inbox owner submitted, and if so which stage it represents.

Categories:
- applied: confirms the owner's application was received/submitted ("thank you for applying", "we received your application").
- screening: an early screening step for an application: online/coding assessment (HackerRank, CodeSignal, etc.), \
one-way video (HireVue), questionnaire, or a request to schedule a recruiter/phone screen.
- interview: an invitation to, or scheduling/confirmation of, a real interview (technical, hiring manager, panel, onsite, final round). \
A recruiter phone screen is screening, not interview.
- offer: a job offer.
- rejected: the company is not moving forward / position filled / application closed.
- other_job: about one of the owner's applications but none of the above (still under review, reminders to finish an application, \
account created on a careers site, withdrawal confirmation, thank-you after interview).
- not_job: everything else - job alerts, "jobs you may be interested in", LinkedIn/Indeed recommendations, newsletters, marketing, \
cold recruiter outreach about roles the owner did not apply to, bootcamp/course ads, personal mail.

Rules:
- company = the HIRING company, short canonical name (e.g. "Amazon", not "Amazon.com Services LLC"). Never the ATS \
(Workday, Greenhouse, Lever, iCIMS, Ashby, SmartRecruiters, Taleo, Jobvite) and never a job board, unless it is truly the employer.
- role = the job title as written, without requisition numbers or locations. null if the email does not say.
- roles = EVERY job title this email is about, each as a separate item. One email can confirm several applications
  ("you applied to: Data Analyst, BI Developer"): list all of them. Use [] if no title is mentioned.
- When unsure between not_job and a job category, prefer not_job unless the email clearly refers to an application by the owner.
"""

TOOL = {
    "name": "record_email",
    "description": "Record the classification of this email.",
    "input_schema": {
        "type": "object",
        "properties": {
            "category": {"type": "string",
                         "enum": ["applied", "screening", "interview", "offer", "rejected", "other_job", "not_job"]},
            "company": {"type": ["string", "null"], "description": "Hiring company, or null"},
            "role": {"type": ["string", "null"], "description": "Job title, or null"},
            "roles": {"type": "array", "items": {"type": "string"},
                      "description": "Every job title this email is about (several if it covers several applications)"},
            "confidence": {"type": "number", "description": "0 to 1"},
            "reason": {"type": "string", "description": "One short sentence"},
        },
        "required": ["category", "company", "role", "roles", "confidence", "reason"],
    },
}


class Classifier:
    def __init__(self, api_key: str, model: str):
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=6)
        self.model = model

    def classify(self, e: dict) -> dict:
        body = e["body"][:4000]
        content = (f"From: {e['sender']}\nSubject: {e['subject']}\nDate: {e['date']}\n\n{body}")
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=300,
            system=SYSTEM,
            tools=[TOOL],
            tool_choice={"type": "tool", "name": "record_email"},
            messages=[{"role": "user", "content": content}],
        )
        for block in resp.content:
            if block.type == "tool_use":
                r = dict(block.input)
                r["confidence"] = float(r.get("confidence") or 0)
                r["roles"] = [str(x).strip() for x in (r.get("roles") or []) if str(x).strip()]
                return r
        return {"category": "not_job", "company": None, "role": None, "confidence": 0, "reason": "no tool output"}


# ---------------------------------------------------------------------------------------------
# Free, local option: Ollama with structured (JSON-schema) output
# ---------------------------------------------------------------------------------------------
import json as _json
import urllib.error as _uerr
import urllib.request as _ureq

_CATS = TOOL["input_schema"]["properties"]["category"]["enum"]
OLLAMA_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": _CATS},
        "company": {"type": ["string", "null"]},
        "role": {"type": ["string", "null"]},
        "roles": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["category", "company", "role", "roles", "confidence", "reason"],
}


class OllamaClassifier:
    def __init__(self, url: str, model: str, timeout: int = 120):
        self.url = url.rstrip("/") + "/api/chat"
        self.model = model
        self.timeout = timeout

    def classify(self, e: dict) -> dict:
        body = (e.get("body") or "")[:2500]  # shorter input = much faster on a laptop
        content = (f"From: {e['sender']}\nSubject: {e['subject']}\nDate: {e['date']}\n\n{body}\n\n"
                   "Answer with JSON only: category, company, role, roles (list of every job title in the email), confidence (0-1), reason (short).")
        payload = _json.dumps({
            "model": self.model,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}],
            "format": OLLAMA_SCHEMA,
            "stream": False,
            "keep_alive": "30m",  # keep the model loaded between refreshes
            "options": {"temperature": 0, "num_ctx": 4096},
        }).encode()
        req = _ureq.Request(self.url, data=payload, headers={"Content-Type": "application/json"})
        try:
            with _ureq.urlopen(req, timeout=self.timeout) as r:
                data = _json.loads(r.read())
        except _uerr.HTTPError as ex:
            detail = ex.read().decode(errors="replace")
            if "not found" in detail.lower():
                raise RuntimeError(f"Ollama model '{self.model}' is not downloaded. Run: ollama pull {self.model}")
            raise RuntimeError(f"Ollama error: {detail[:200]}")
        except (_uerr.URLError, ConnectionError, TimeoutError) as ex:
            raise RuntimeError(f"Can't reach Ollama at {self.url} - is the Ollama app running? ({ex})")
        raw = (data.get("message") or {}).get("content", "")
        try:
            r = _json.loads(raw)
        except Exception:
            m = __import__("re").search(r"\{.*\}", raw, __import__("re").S)
            r = _json.loads(m.group(0)) if m else {}
        cat = r.get("category") if r.get("category") in _CATS else "not_job"
        clean = lambda v: (str(v).strip() or None) if v not in (None, "", "null", "None", "N/A", "unknown") else None
        try:
            conf = float(r.get("confidence", 0.8))
        except (TypeError, ValueError):
            conf = 0.8
        roles = [str(x).strip() for x in (r.get("roles") or []) if clean(x)] if isinstance(r.get("roles"), list) else []
        return {"category": cat, "company": clean(r.get("company")), "role": clean(r.get("role")), "roles": roles,
                "confidence": conf if 0 <= conf <= 1 else 0.8, "reason": str(r.get("reason", ""))[:300]}


class RulesFirst:
    """Rules answer obvious emails instantly; the model only sees the rest; rules double-check its answer."""

    def __init__(self, model_classifier, model_name: str):
        self.inner = model_classifier
        self.model_name = model_name
        self.stats = {"rules": 0, "model": 0}

    def classify(self, e: dict) -> dict:
        from .rules import postcheck, prefilter
        r = prefilter(e)
        if r is not None:
            self.stats["rules"] += 1
            r["_by"] = "rules"
            return r
        self.stats["model"] += 1
        r = postcheck(e, self.inner.classify(e))
        r["_by"] = self.model_name
        return r


def make_classifier(cfg: dict) -> RulesFirst:
    if cfg.get("CLASSIFIER", "ollama") == "claude":
        return RulesFirst(Classifier(cfg["ANTHROPIC_API_KEY"], cfg["CLAUDE_MODEL"]), cfg["CLAUDE_MODEL"])
    return RulesFirst(OllamaClassifier(cfg["OLLAMA_URL"], cfg["OLLAMA_MODEL"]), cfg["OLLAMA_MODEL"])