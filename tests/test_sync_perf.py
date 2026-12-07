import json, tempfile, os
import tracker.sync as S
from tracker.store import Store

def mk(i, cat="applied"):
    return dict(msgid=str(1000+i), thrid=str(i), date=f"2026-10-{1+i%28:02d}T10:00:00-04:00",
                sender=f"Co{i} <hr@co{i}.com>", subject="Thanks for applying", body="x")

class Clf:
    model_name="m"
    def __init__(s, fail=()): s.fail=set(fail); s.stats={"rules":0,"model":0}
    def classify(s,e):
        if e["msgid"] in s.fail: raise RuntimeError("Ollama closed")
        s.stats["model"]+=1
        return {"category":"applied","company":"Co"+e["msgid"],"role":"Analyst","confidence":.9,"reason":"","_by":"m"}

def setup(emails, fail=()):
    d=tempfile.mkdtemp(); cfg=dict(START_DATE="2026-08-01",GMAIL_ADDRESS="a",GMAIL_APP_PASSWORD="b",DATA_DIR=d,CLASSIFIER="ollama",OLLAMA_CONCURRENCY=1)
    st=Store(os.path.join(d,"t.db"))
    S.fetch_new_emails=lambda a,b,since,known,log=print,state=None,**k:([e for e in emails if e["msgid"] not in known],{"uidvalidity":"1","last_uid":99,"since":"2026-08-01"})
    S.fetch_bodies=lambda *a,**k:{}
    return cfg, st

def test_failed_email_is_retried_and_bookmark_still_moves():
    emails=[mk(i) for i in range(5)]
    cfg,st=setup(emails)
    S.make_classifier=lambda cfg: Clf(fail={"1002"})
    S.run_sync(cfg,st)
    assert json.loads(st.get_meta("retry_ids"))==["1002"] and json.loads(st.get_meta("imap_state"))["last_uid"]==99
    fetched=[]
    S.fetch_new_emails=lambda *a,**k:([], {"uidvalidity":"1","last_uid":99,"since":"2026-08-01"})
    S.fetch_messages=lambda a,b,ids: fetched.extend(ids) or [e for e in emails if e["msgid"] in ids]
    S.make_classifier=lambda cfg: Clf()
    r=S.run_sync(cfg,st)
    assert fetched==["1002"] and r["new"]==1 and json.loads(st.get_meta("retry_ids"))==[] and len(st.known_ids())==5

def test_long_scan_updates_dashboard_progressively():
    emails=[mk(i) for i in range(35)]
    cfg,st=setup(emails)
    S.make_classifier=lambda cfg: Clf()
    calls=[]; real=S.rebuild
    S.rebuild=lambda store,cfg: calls.append(1) or real(store,cfg)
    S.run_sync(cfg,st); S.rebuild=real
    assert len(calls)>=4   # every 10 job emails + final
