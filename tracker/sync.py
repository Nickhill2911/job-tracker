"""One refresh: fetch new emails -> classify (rules first, then Ollama or Claude) -> store -> rebuild applications.

Refreshes are incremental: Gmail is only asked for mail that arrived since the last check,
so a refresh with nothing new takes about a second.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path

from .builder import build
from .classify import make_classifier
from .gmail_imap import fetch_bodies, fetch_messages, fetch_new_emails
from .store import Store

_lock = threading.Lock()
STATE = {"running": False, "message": "Idle", "progress": ""}


def _log(msg: str):
    STATE["progress"] = msg
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def run_sync(cfg: dict, store: Store, quiet: bool = False) -> dict:
    if not _lock.acquire(blocking=False):
        return {"ok": False, "busy": True, "message": "A refresh is already running"}
    STATE.update(running=True, message="Refreshing…", progress="Checking Gmail…")
    started = datetime.now().astimezone()
    t0 = time.monotonic()
    log = (lambda m: STATE.update(progress=m)) if quiet else _log
    try:
        since = date.fromisoformat(cfg["START_DATE"])
        state = json.loads(store.get_meta("imap_state", "{}") or "{}")
        emails, new_state = fetch_new_emails(cfg["GMAIL_ADDRESS"], cfg["GMAIL_APP_PASSWORD"], since,
                                             store.known_ids(), log=log, state=state)
        retry = [m for m in json.loads(store.get_meta("retry_ids", "[]") or "[]") if m not in {e["msgid"] for e in emails}]
        if retry:  # emails that failed last time (e.g. Ollama was closed) - fetch just those again
            emails += fetch_messages(cfg["GMAIL_ADDRESS"], cfg["GMAIL_APP_PASSWORD"], retry)
        # the mailbox bookmark always moves forward; failures are tracked in retry_ids instead
        store.set_meta("imap_state", json.dumps(new_state))
        t_gmail = time.monotonic() - t0

        job, failed = 0, []
        t1 = time.monotonic()
        if emails:
            clf = make_classifier(cfg)
            total = len(emails)
            STATE["progress"] = f"Sorting {total} new email(s)…"
            workers = cfg.get("CLAUDE_CONCURRENCY", 4) if cfg.get("CLASSIFIER") == "claude" else cfg.get("OLLAMA_CONCURRENCY", 1)
            done, since_rebuild = 0, 0
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                futs = {pool.submit(clf.classify, e): e for e in emails}
                for f in as_completed(futs):
                    e = futs[f]
                    done += 1
                    try:
                        r = f.result()
                    except Exception as ex:
                        failed.append(e["msgid"])
                        if len(failed) <= 3:
                            _log(f"Could not sort '{e['subject'][:60]}': {ex}")
                        continue
                    store.save(e, r, r.pop("_by", "model"))
                    job += r["category"] != "not_job"
                    since_rebuild += r["category"] != "not_job"
                    STATE["progress"] = f"Sorted {done}/{total} new emails…"
                    if since_rebuild >= 10:  # long first scans: show results on the dashboard as they arrive
                        rebuild(store, cfg)
                        since_rebuild = 0
                    if total > 20 and done % 25 == 0:
                        _log(f"Sorted {done}/{total} ({clf.stats['rules']} by rules, {clf.stats['model']} by {clf.model_name})")
        store.set_meta("retry_ids", json.dumps(failed))
        t_sort = time.monotonic() - t1

        backfill_bodies(cfg, store)
        apps = rebuild(store, cfg)
        if emails:
            st = clf.stats
            msg = f"{len(emails)} new email(s), {job} about applications · {len(apps)} applications"
            _log(f"Refresh done in {time.monotonic() - t0:.1f}s · Gmail {t_gmail:.1f}s · sorting {t_sort:.1f}s "
                 f"({st['rules']} by rules, {st['model']} by {clf.model_name})"
                 + (f" · {len(failed)} failed, will retry next refresh" if failed else ""))
        else:
            msg = f"Up to date · {len(apps)} applications"
        store.set_meta("last_sync", started.isoformat(timespec="seconds"))
        store.set_meta("last_status", msg)
        STATE["message"] = msg
        return {"ok": True, "message": msg, "new": len(emails)}
    except Exception as ex:
        msg = f"Refresh failed: {ex}"
        store.set_meta("last_status", msg)
        STATE["message"] = msg
        _log(msg)
        return {"ok": False, "message": msg}
    finally:
        STATE["running"] = False
        _lock.release()


def rebuild(store: Store, cfg: dict) -> list[dict]:
    apps = build(store.job_emails())
    blob = json.dumps(apps, indent=1)
    out = Path(cfg.get("DATA_DIR", "data")) / "applications.json"
    if not out.exists() or out.read_text() != blob:
        out.write_text(blob)
    store.set_meta("data_version", hashlib.sha1(blob.encode()).hexdigest()[:12])
    return apps


def backfill_bodies(cfg: dict, store: Store, msgids: list[str] | None = None):
    """Older rows (saved before summaries existed) have no email text - download it once."""
    missing = store.missing_bodies(msgids)
    if not missing:
        return
    try:
        got = fetch_bodies(cfg["GMAIL_ADDRESS"], cfg["GMAIL_APP_PASSWORD"], missing, log=_log)
        for mid in missing:  # '' marks "tried, not found" so it isn't retried every refresh
            store.set_body(mid, got.get(mid, ""))
    except Exception as ex:
        _log(f"Could not download older email text: {ex}")
