"""Summarize an application's emails with a local Ollama model (nothing leaves your Mac)."""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request

PROMPT = """You are helping a job seeker keep track of one job application.
Below are all the emails about their application to {company} for the role "{role}", oldest first.

Write a short summary using ONLY facts stated in these emails. Do not guess or invent anything.
Use exactly this format (plain text, no extra sections):

**Status:** one sentence on where this application stands now.

**What happened:**
- <date>: <what this email said, in a few words>

**Next steps / deadlines:**
- <anything the candidate must do, with due dates, times or links mentioned> (write "- Nothing pending" if none)

**Contacts:**
- <recruiter or sender names / email addresses mentioned> (write "- None mentioned" if none)

EMAILS:
{emails}
"""


class OllamaError(RuntimeError):
    pass


def fingerprint(emails: list[dict]) -> str:
    return hashlib.sha1("|".join(e["msgid"] for e in emails).encode()).hexdigest()


def summarize(url: str, model: str, company: str, role: str, emails: list[dict], timeout: int = 180) -> str:
    parts = []
    for e in emails[-8:]:  # keep the prompt inside the same 4k context used for sorting (no model reload)
        body = (e.get("body") or "(email text not available)")[:1200]
        parts.append(f"--- {e['date'][:10]} | {e.get('category')} | From: {e.get('sender')} | Subject: {e.get('subject')}\n{body}")
    prompt = PROMPT.format(company=company, role=role, emails="\n\n".join(parts))
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "keep_alive": "30m",
        "options": {"temperature": 0.1, "num_ctx": 4096},
    }).encode()
    req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=payload,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as ex:
        detail = ex.read().decode(errors="replace")
        if "not found" in detail.lower():
            raise OllamaError(f"Model '{model}' isn't downloaded yet. In Terminal run: ollama pull {model}")
        raise OllamaError(f"Ollama error: {detail[:200]}")
    except (urllib.error.URLError, ConnectionError, TimeoutError) as ex:
        raise OllamaError("Can't reach Ollama. Open the Ollama app (or run `ollama serve`) and try again."
                          f" ({getattr(ex, 'reason', ex)})")
    text = (data.get("message") or {}).get("content", "").strip()
    if not text:
        raise OllamaError("Ollama returned an empty answer. Try Regenerate.")
    return text
