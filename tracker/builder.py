"""Turn classified emails into one record per application (company + role), with no duplicates.

Rebuilt from scratch on every sync from the stored classifications, so the result is deterministic
and never double-counts. Matching order for each email (oldest first):
  1. Same Gmail thread as an existing application  -> same application
  2. Same company + same/similar job title          -> same application
  3. Follow-up (screening/interview/offer/rejected) with no title match
     -> the most recent open application at that company
  4. Otherwise a new application (only 'applied' or stage emails create one; 'other_job' never does)
"""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

STAGES = ["applied", "screening", "interview", "offer"]
RANK = {s: i for i, s in enumerate(STAGES)}
MIN_CONFIDENCE = 0.5
REAPPLY_GAP_DAYS = 45  # applying to the same role again after this long counts as a new application

_SUFFIX = r"\b(inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|plc|gmbh|ag|sa|the)\b"

ATS = {
    "myworkday": "Workday", "workday": "Workday", "greenhouse": "Greenhouse", "lever.co": "Lever",
    "icims": "iCIMS", "ashbyhq": "Ashby", "smartrecruiters": "SmartRecruiters", "taleo": "Taleo",
    "jobvite": "Jobvite", "successfactors": "SuccessFactors", "linkedin": "LinkedIn", "indeed": "Indeed",
    "hirevue": "HireVue", "workable": "Workable", "bamboohr": "BambooHR", "oraclecloud": "Oracle",
    "eightfold": "Eightfold", "phenom": "Phenom", "breezy": "Breezy", "jazzhr": "JazzHR",
}


def norm_company(s: str) -> str:
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(_SUFFIX, " ", s)
    return re.sub(r"\s+", " ", s).strip()


_LOCATION_TAIL = re.compile(
    r"\s*[-–—|,@]\s*(remote|hybrid|on-?site|in-?office|(?:[a-z .']+,\s*)?(?:[a-z]{2}|usa|us|united states)\b)[^-–—|]*$", re.I)


def norm_role(s: str | None) -> str:
    if not s:
        return ""
    s = s.lower()
    for _ in range(2):                                             # "Data Analyst - Dallas, TX - Remote"
        s = _LOCATION_TAIL.sub("", s)
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)                       # (Remote), [R12345]
    s = re.sub(r"\b(req|job|id|jr|r|position)\s*[#:\-]?\s*\d{3,}\b", " ", s)
    s = re.sub(r"\b\d{4,}\b", " ", s)                              # bare requisition numbers
    s = re.sub(r"\b(sr)\b", "senior", s)
    s = re.sub(r"\b(jr)\b", "junior", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def same_company(a: str, b: str) -> bool:
    """'amazon' == 'amazon com services', 'jp morgan chase' ~ 'jpmorgan chase'."""
    if a == b or a.replace(" ", "") == b.replace(" ", ""):
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 3 and (long_ + " ").startswith(short + " ")


# words that don't change which job it is
FILLER = {"remote", "hybrid", "onsite", "on", "site", "office", "full", "time", "fulltime", "part", "parttime",
          "contract", "temporary", "temp", "permanent", "the", "a", "an", "and", "of", "for", "in", "at", "to",
          "position", "role", "job", "opening", "us", "usa", "fte", "w2"}
# words that DO make it a different job (level / seniority)
LEVEL = {"i", "ii", "iii", "iv", "v", "1", "2", "3", "4", "5", "senior", "junior", "lead", "principal", "staff",
         "intern", "internship", "associate", "entry", "mid", "head", "chief", "vp", "director", "manager",
         "supervisor", "trainee", "apprentice", "co", "op", "summer", "fall", "spring", "winter"}


def _tokens(r: str) -> list[str]:
    return [w for w in r.split() if w not in FILLER]


def role_similar(a: str, b: str, loose: bool = False) -> bool:
    """Same job title? 'Data Analyst (Remote) R123' == 'Data Analyst', but
    'Data Analyst' != 'Business Analyst', 'Analyst I' != 'Analyst II', 'Analyst' != 'Data Analyst'.
    loose=True (for follow-up emails) also accepts mostly-overlapping titles."""
    if not a or not b:
        return False
    ta, tb = _tokens(a), _tokens(b)
    sa, sb = set(ta), set(tb)
    if sa == sb:
        return True
    la, lb = sa & LEVEL, sb & LEVEL
    if la != lb and not (loose and (not la or not lb)):  # follow-ups may omit the level ("Analyst" vs "Analyst II")
        return False
    if la != lb:  # loose + one side has no level: compare the rest of the title
        sa, sb, ta, tb = sa - LEVEL, sb - LEVEL, [w for w in ta if w not in LEVEL], [w for w in tb if w not in LEVEL]
        if sa == sb:
            return True
    if SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio() >= 0.92:   # typos, plurals
        return True
    if loose and sa and sb:
        return len(sa & sb) / len(sa | sb) >= 0.6
    return False


def _roles_of(e: dict) -> list[str]:
    """All job titles an email is about (one confirmation can list several positions)."""
    raw = e.get("roles")
    roles: list[str] = []
    if raw:
        try:
            roles = [str(r).strip() for r in (json.loads(raw) if isinstance(raw, str) else raw) if str(r).strip()]
        except Exception:
            roles = []
    if e.get("role") and not any(norm_role(r) == norm_role(e["role"]) for r in roles):
        roles.insert(0, e["role"].strip())
    seen, out = set(), []
    for r in roles:
        k = norm_role(r)
        if k and k not in seen:
            seen.add(k)
            out.append(r)
    return out or [None]


def source_of(sender: str) -> str:
    s = sender.lower()
    for k, v in ATS.items():
        if k in s:
            return v
    return "Direct"


def _days(a: str, b: str) -> int:
    from datetime import date
    return abs((date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days)


def build(emails: list[dict]) -> list[dict]:
    apps: list[dict] = []
    by_company: dict[str, list[dict]] = {}
    by_thread: dict[str, list[dict]] = {}

    for e0 in sorted(emails, key=lambda x: x["date"]):
        cat = e0["category"]
        if cat == "not_job" or not e0.get("company") or (e0.get("confidence") or 0) < MIN_CONFIDENCE:
            continue
        ck = norm_company(e0["company"])
        if not ck:
            continue
        if ck not in by_company:  # map to an existing spelling of the same company
            ck = next((k for k in by_company if same_company(k, ck)), ck)
        roles = _roles_of(e0)
        for idx, role in enumerate(roles):  # one email about 3 positions -> 3 applications
            _merge(apps, by_company, by_thread, e0, cat, ck, role, idx if len(roles) > 1 else None)

    return [{k: v for k, v in a.items() if not k.startswith("_")} for a in apps]


def _merge(apps, by_company, by_thread, e, cat, ck, role, idx):
    rk = norm_role(role)
    day = e["date"][:10]
    cands = by_company.get(ck, [])
    thread_apps = [a for a in by_thread.get(e.get("thrid") or "", []) if a["_ck"] == ck]
    match = None

    if rk:
        # 1. same company + same title (strict). Gmail threads are NOT trusted on their own here, because
        #    Gmail often threads "Thank you for applying" emails for different roles together.
        sims = [a for a in cands if role_similar(a["_rk"], rk)]
        if not sims and cat != "applied":   # follow-ups may phrase the title a bit differently
            sims = [a for a in cands if role_similar(a["_rk"], rk, loose=True)]
        if sims:
            match = max(sims, key=lambda a: (a in thread_apps, a["updated"]))
            if cat == "applied" and match["_closed"] and _days(day, match["updated"]) > REAPPLY_GAP_DAYS:
                match = None  # re-applied to the same role long after it closed = new application
        else:
            # an application at this company whose title we never learned ("Role not stated")
            unknown = [a for a in cands if not a["_rk"]]
            if cat == "applied":
                unknown = [a for a in unknown if _days(day, a["applied"]) <= 3]
            if unknown:
                match = max(unknown, key=lambda a: (a in thread_apps, a["updated"]))
            # otherwise: a different role at the same company -> its own application
    else:
        # 2. no title in the email: same thread first, then the most recent open application there
        pool = thread_apps or cands
        if cat == "applied":
            pool = [a for a in pool if _days(day, a["applied"]) <= 3]  # duplicate confirmation
        if pool:
            open_ = [a for a in pool if not a["_closed"]]
            match = max(open_ or pool, key=lambda a: a["updated"])

    if not match:
        if cat == "other_job":
            return
        base = e.get("msgid") or f"{ck}-{day}"
        match = {
            "company": e["company"].strip(), "role": (role or "").strip() or "Role not stated",
            "applied": day, "updated": day, "reached": "applied", "rejected": False,
            "source": source_of(e.get("sender", "")), "emails": 0,
            "id": base if idx is None else f"{base}-{idx}", "events": [],
            "_ck": ck, "_rk": rk, "_closed": False,
        }
        apps.append(match)
        by_company.setdefault(ck, []).append(match)

    # merge this email into the application
    match["emails"] += 1
    match["events"].append({"date": day, "stage": cat if cat != "other_job" else "update",
                            "subject": e.get("subject", ""), "msgid": e.get("msgid"),
                            "sender": e.get("sender", "")})
    match["updated"] = max(match["updated"], day)
    match["applied"] = min(match["applied"], day)
    if rk and not match["_rk"]:
        match["_rk"], match["role"] = rk, role.strip()
    if match["source"] == "Direct":
        match["source"] = source_of(e.get("sender", ""))
    if cat in RANK and RANK[cat] > RANK[match["reached"]]:
        match["reached"] = cat
    if cat == "rejected" and match["reached"] != "offer":
        match["rejected"] = True
    if cat == "offer":
        match["rejected"] = False
    match["_closed"] = match["rejected"] or match["reached"] == "offer"
    if e.get("thrid"):
        lst = by_thread.setdefault(e["thrid"], [])
        if match not in lst:
            lst.append(match)