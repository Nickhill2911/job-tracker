"""Job Application Tracker - local server that refreshes from Gmail every few minutes.

  python app.py              start the dashboard (http://localhost:8080) + auto-refresh every N minutes
  python app.py --sync-once  run one sync in the terminal and exit
  python app.py --rebuild    rebuild applications from stored results (no Gmail / Claude calls)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"


def _load_env():
    """Read .env from the project folder. Values in .env always win over anything set in the Terminal."""
    if not ENV_FILE.exists():
        if os.getenv("GMAIL_ADDRESS"):  # settings provided another way (e.g. exported in the Terminal)
            return
        near = [p.name for p in ROOT.iterdir() if p.name.lower() in ("env.txt", ".env.txt", "env", ".env.rtf", "_.env")]
        hint = f" Found '{near[0]}' - rename it:  mv {near[0]} .env" if near else " Create it:  cp .env.example .env"
        sys.exit(f"No .env file in {ROOT}.{hint}")
    head = ENV_FILE.read_text(errors="replace")[:200]
    if head.lstrip().startswith("{\\rtf"):
        sys.exit(".env was saved as Rich Text by TextEdit. Fix: open it in TextEdit, choose Format > Make Plain Text, "
                 "save, then start again (or recreate it with:  nano .env).")
    load_dotenv(ENV_FILE, override=True)


_load_env()

from tracker.store import Store  # noqa: E402
from tracker.ollama import OllamaError, fingerprint, summarize  # noqa: E402
from tracker.sync import STATE, backfill_bodies, rebuild, run_sync  # noqa: E402


def load_config() -> dict:
    cfg = {
        "GMAIL_ADDRESS": os.getenv("GMAIL_ADDRESS", "").strip(),
        "GMAIL_APP_PASSWORD": os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip(),
        "ANTHROPIC_API_KEY": os.getenv("ANTHROPIC_API_KEY", "").strip(),
        "CLAUDE_MODEL": os.getenv("CLAUDE_MODEL", "claude-haiku-5-5").strip(),
        "CLASSIFIER": os.getenv("CLASSIFIER", "ollama").strip().lower(),
        "OLLAMA_CONCURRENCY": int(os.getenv("OLLAMA_CONCURRENCY", "1")),
        "START_DATE": os.getenv("START_DATE", f"{date.today().year}-01-01").strip(),
        "SYNC_INTERVAL_MINUTES": os.getenv("SYNC_INTERVAL_MINUTES", "5").strip(),
        "CLAUDE_CONCURRENCY": int(os.getenv("CLAUDE_CONCURRENCY", "4")),
        "PORT": int(os.getenv("PORT", "8080")),
        "OLLAMA_URL": os.getenv("OLLAMA_URL", "http://localhost:11434").strip(),
        "OLLAMA_MODEL": os.getenv("OLLAMA_MODEL", "qwen2.5:7b").strip(),
        "DATA_DIR": str(ROOT / os.getenv("DATA_DIR", "data")),
    }
    if cfg["CLASSIFIER"] not in ("ollama", "claude"):
        sys.exit("CLASSIFIER must be 'ollama' (free, local) or 'claude'")
    need = ["GMAIL_ADDRESS", "GMAIL_APP_PASSWORD"] + (["ANTHROPIC_API_KEY"] if cfg["CLASSIFIER"] == "claude" else [])
    missing = [k for k in need if not cfg[k]]
    if missing:
        sys.exit(f"Missing in .env: {', '.join(missing)}  (copy .env.example to .env and fill it in)")
    try:
        date.fromisoformat(cfg["START_DATE"])
        cfg["SYNC_INTERVAL_MINUTES"] = max(1, int(cfg["SYNC_INTERVAL_MINUTES"]))
    except Exception:
        sys.exit("START_DATE must look like 2026-08-01 and SYNC_INTERVAL_MINUTES must be a whole number like 5")
    return cfg


def reclassify(cfg: dict, store: Store, company: str = "*"):
    """Re-sort job emails that are already saved (uses their stored text - no Gmail download)."""
    from tracker.builder import norm_company, same_company
    from tracker.classify import make_classifier
    rows = store.job_emails()
    if company != "*":
        want = norm_company(company)
        rows = [r for r in rows if r.get("company") and same_company(norm_company(r["company"]), want)]
    if not rows:
        print("No saved job emails match." if company != "*" else "No saved job emails yet.")
        return
    if cfg["CLASSIFIER"] == "ollama":
        check_ollama(cfg)
    clf = make_classifier(cfg)
    print(f"Re-sorting {len(rows)} saved job email(s){'' if company == '*' else ' for ' + company}…")
    changed = 0
    for i, row in enumerate(rows, 1):
        e = {k: row.get(k) for k in ("msgid", "thrid", "date", "sender", "subject")}
        e["body"] = row.get("body") or ""
        try:
            r = clf.classify(e)
        except Exception as ex:
            print(f"  skipped '{(row.get('subject') or '')[:50]}': {ex}")
            continue
        by = r.pop("_by", "model")
        if (r["category"], r.get("company"), r.get("role"), r.get("roles")) != (
                row["category"], row.get("company"), row.get("role"), json.loads(row.get("roles") or "[]")):
            changed += 1
        store.save(e, r, by)
        if i % 10 == 0 or i == len(rows):
            print(f"  {i}/{len(rows)}")
    apps = rebuild(store, cfg)
    print(f"Done: {changed} email(s) changed · {len(apps)} applications now. Reload the dashboard.")


def check_ollama(cfg: dict):
    """Make sure Ollama is running and the model is downloaded; fall back to a model you already have."""
    import urllib.request
    try:
        with urllib.request.urlopen(cfg["OLLAMA_URL"].rstrip("/") + "/api/tags", timeout=5) as r:
            have = [m["name"] for m in json.loads(r.read()).get("models", [])]
    except Exception:
        print("\n⚠️  Ollama isn't running. Open the Ollama app (or run `ollama serve`), then restart this app.\n")
        return
    want = cfg["OLLAMA_MODEL"]
    norm = lambda n: n if ":" in n else n + ":latest"
    if norm(want) in {norm(h) for h in have}:
        print(f"Sorting emails with rules + Ollama ({want}) - free, on your Mac")
        return
    fallback = next((h for h in have if not h.startswith(("nomic", "mxbai", "all-minilm"))), None)
    print(f"\n⚠️  Model '{want}' isn't downloaded. For best accuracy run:  ollama pull {want}")
    if fallback:
        print(f"    Using '{fallback}' for now.\n")
        cfg["OLLAMA_MODEL"] = fallback
    else:
        print("    No Ollama models found - emails can't be sorted until you pull one.\n")


def create_app(cfg: dict, store: Store):
    from flask import Flask, Response, jsonify, request

    app = Flask(__name__)
    template = (ROOT / "templates" / "dashboard.html").read_text()

    def apps_json():
        p = Path(cfg["DATA_DIR"]) / "applications.json"
        return json.loads(p.read_text()) if p.exists() else []

    def meta():
        return {
            "sample": False,
            "asOf": date.today().isoformat(),
            "lastSync": store.get_meta("last_sync"),
            "status": store.get_meta("last_status", "Not refreshed yet"),
            "interval": cfg["SYNC_INTERVAL_MINUTES"],
            "version": store.get_meta("data_version", ""),
            "aiModel": cfg["OLLAMA_MODEL"],
            "running": STATE["running"],
        }

    @app.get("/")
    def index():
        page = (template
                .replace("__DATA__", json.dumps(apps_json()).replace("</", "<\\/"))
                .replace("__META__", json.dumps(meta()).replace("</", "<\\/")))
        return Response(page, mimetype="text/html")

    @app.get("/api/applications")
    def api_apps():
        return jsonify(apps_json())

    @app.get("/api/status")
    def api_status():
        return jsonify({**meta(), "progress": STATE["progress"], "message": STATE["message"]})

    @app.get("/api/summary/<app_id>")
    def api_summary(app_id):
        a = next((x for x in apps_json() if str(x.get("id")) == app_id), None)
        if not a:
            return jsonify({"ok": False, "error": "Application not found - click Refresh"}), 404
        ids = [e["msgid"] for e in a.get("events", []) if e.get("msgid")]
        emails = store.emails_by_ids(ids)
        fp = fingerprint(emails) + cfg["OLLAMA_MODEL"]
        cached = store.get_summary(app_id)
        if cached and cached["fingerprint"] == fp and request.args.get("refresh") != "1":
            return jsonify({"ok": True, "summary": cached["summary"], "model": cached["model"],
                            "cached": True, "created": cached["created_at"]})
        if any(not e.get("body") for e in emails):
            backfill_bodies(cfg, store, ids)
            emails = store.emails_by_ids(ids)
        try:
            text = summarize(cfg["OLLAMA_URL"], cfg["OLLAMA_MODEL"], a["company"], a["role"], emails)
        except OllamaError as ex:
            return jsonify({"ok": False, "error": str(ex)}), 503
        store.save_summary(app_id, fp, cfg["OLLAMA_MODEL"], text)
        return jsonify({"ok": True, "summary": text, "model": cfg["OLLAMA_MODEL"], "cached": False})

    @app.post("/api/sync")
    def api_sync():
        if STATE["running"]:  # an automatic refresh is already in progress - the page just waits for it
            return jsonify({"ok": True, "busy": True, "message": "Already refreshing"})
        threading.Thread(target=run_sync, args=(cfg, store), daemon=True).start()
        return jsonify({"ok": True, "message": "Refresh started"})

    return app


def main():
    ap = argparse.ArgumentParser(description="Job Application Tracker")
    ap.add_argument("--sync-once", action="store_true", help="run one sync and exit")
    ap.add_argument("--rebuild", action="store_true", help="rebuild from stored results and exit")
    ap.add_argument("--check", action="store_true", help="show the settings being used and test Ollama, then exit")
    ap.add_argument("--reclassify", nargs="?", const="*", metavar="COMPANY",
                    help="re-sort already-saved job emails (all, or just one company) with the current rules/model")
    args = ap.parse_args()

    cfg = load_config()
    store = Store(Path(cfg["DATA_DIR"]) / "tracker.db")

    if args.check:
        print(f"Settings from: {ENV_FILE}")
        for k in ("GMAIL_ADDRESS", "CLASSIFIER", "OLLAMA_URL", "OLLAMA_MODEL", "START_DATE", "SYNC_INTERVAL_MINUTES", "PORT"):
            print(f"  {k}={cfg[k]}")
        print(f"  GMAIL_APP_PASSWORD={'set (' + str(len(cfg['GMAIL_APP_PASSWORD'])) + ' characters)' if cfg['GMAIL_APP_PASSWORD'] else 'MISSING'}")
        if cfg["CLASSIFIER"] == "ollama":
            check_ollama(cfg)
        return
    if args.reclassify:
        reclassify(cfg, store, args.reclassify)
        return
    if args.rebuild:
        print(f"{len(rebuild(store, cfg))} applications rebuilt")
        return
    if args.sync_once:
        r = run_sync(cfg, store)
        sys.exit(0 if r["ok"] else 1)

    print(f"Settings from: {ENV_FILE}")
    print(f"  CLASSIFIER={cfg['CLASSIFIER']}  OLLAMA_MODEL={cfg['OLLAMA_MODEL']}  START_DATE={cfg['START_DATE']}  "
          f"SYNC_INTERVAL_MINUTES={cfg['SYNC_INTERVAL_MINUTES']}")
    if cfg["CLASSIFIER"] == "ollama":
        check_ollama(cfg)
    else:
        print(f"Sorting emails with rules + Claude ({cfg['CLAUDE_MODEL']})")

    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.interval import IntervalTrigger

    rebuild(store, cfg)
    n = cfg["SYNC_INTERVAL_MINUTES"]
    sched = BackgroundScheduler()
    # first run right away, then every n minutes; never two at once
    sched.add_job(run_sync, IntervalTrigger(minutes=n), args=(cfg, store),
                  id="auto_refresh", next_run_time=datetime.now(), max_instances=1, coalesce=True)
    sched.start()
    print(f"Auto-refresh every {n} minute{'s' if n > 1 else ''} (first check now)")

    print(f"Dashboard: http://localhost:{cfg['PORT']}   (Ctrl+C to stop)")
    create_app(cfg, store).run(host="0.0.0.0", port=cfg["PORT"], debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()