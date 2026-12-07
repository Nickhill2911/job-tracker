"""End-to-end smoke test: real server code, fake Gmail + fake Claude + fake Ollama."""
import os, sys, time, json, threading, tempfile, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.update(GMAIL_ADDRESS="x@gmail.com", GMAIL_APP_PASSWORD="x", ANTHROPIC_API_KEY="", CLASSIFIER="ollama",
                  START_DATE="2026-08-01", DATA_DIR=tempfile.mkdtemp(), PORT="8099", OLLAMA_URL="http://127.0.0.1:11499")
import app as A
import tracker.sync as S

FAKE = [
 dict(msgid="1873000000000000001",thrid="a",date="2026-11-14T09:00:00-05:00",sender="Baptist Health <careers@baptist.org>",subject="We received your application",body="Thank you for applying."),
 dict(msgid="1873000000000000002",thrid="b",date="2026-11-14T09:05:00-05:00",sender="Baptist Health <no-reply@myworkday.com>",subject="Application received: Clinical Systems Analyst I",body="Clinical Systems Analyst I received."),
 dict(msgid="1873000000000000003",thrid="c",date="2026-11-14T12:00:00-05:00",sender="Jane Doe <jane@baptist.org>",subject="Next steps - phone screen",body="Hi, I'm Jane the recruiter. Please book a 20 min call by Nov 20."),
 dict(msgid="1873000000000000004",thrid="d",date="2026-11-03T09:00:00-05:00",sender="LinkedIn <jobs@linkedin.com>",subject="30 new jobs",body="..."),
 dict(msgid="1873000000000000005",thrid="e",date="2026-11-16T09:00:00-05:00",sender="Cone Health <no-reply@myworkday.com>",subject="Thanks for applying",body="Clinical Informatics Specialist I"),
]
LABEL = {"1":("applied","Baptist Health",None),"2":("applied","Baptist Health","Clinical Systems Analyst I"),"3":("screening","Baptist Health",None),
         "4":("not_job",None,None),"5":("applied","Cone Health","Clinical Informatics Specialist I")}
calls=[]
fetch_log=[]
def fake_fetch(addr,pw,since,known,log=print,state=None,**k):
    last=int((state or {}).get("last_uid") or 0); fetch_log.append(last)
    new=[e for i,e in enumerate(FAKE,1) if i>last and e["msgid"] not in known]
    return new, {"uidvalidity":"1","last_uid":len(FAKE),"since":str(since)}
S.fetch_new_emails=fake_fetch
class FakeClf:
    model_name="fake"; stats={"rules":0,"model":0}
    def __init__(self,*a): pass
    def classify(self,e):
        calls.append(e["msgid"]); c,co,r=LABEL[e["msgid"][-1]]
        return dict(category=c,company=co,role=r,confidence=0.95,reason="test")
S.make_classifier=lambda cfg: FakeClf()

ollama_calls=[]
class FakeOllama(BaseHTTPRequestHandler):
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ollama_calls.append(body)
        out=json.dumps({"message":{"role":"assistant","content":"**Status:** Recruiter asked for a phone screen.\n\n**What happened:**\n- Nov 14: Application received\n- Nov 14: Recruiter Jane asked to book a call\n\n**Next steps / deadlines:**\n- Book a 20-minute call by Nov 20\n\n**Contacts:**\n- Jane Doe (jane@baptist.org)"}}).encode()
        self.send_response(200);self.send_header("Content-Type","application/json");self.end_headers();self.wfile.write(out)
    def log_message(self,*a): pass
threading.Thread(target=HTTPServer(("127.0.0.1",11499),FakeOllama).serve_forever,daemon=True).start()

cfg=A.load_config(); store=A.Store(os.path.join(cfg["DATA_DIR"],"tracker.db"))
flask_app=A.create_app(cfg,store)
if "--serve" in sys.argv:
    from flask import Response
    _js=sys.argv[sys.argv.index("--serve")+1]
    flask_app.add_url_rule("/t","t",lambda: Response(urllib.request.urlopen("http://127.0.0.1:8099/").read().decode().replace("</body>",f"<script>setTimeout(()=>{{{_js}}},300)</script></body>"),mimetype="text/html"))
threading.Thread(target=lambda: flask_app.run(port=8099,use_reloader=False,threaded=True),daemon=True).start(); time.sleep(1)
get=lambda p: urllib.request.urlopen("http://127.0.0.1:8099"+p).read()
urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8099/api/sync",method="POST")); time.sleep(1.5)
apps=json.loads(get("/api/applications"))
print([(a["company"],a["role"],a["reached"],a["emails"]) for a in apps])
assert len(apps)==2, "Baptist should be ONE application"
bap=[a for a in apps if a["company"]=="Baptist Health"][0]
s1=json.loads(get(f"/api/summary/{bap['id']}")); s2=json.loads(get(f"/api/summary/{bap['id']}"))
assert s1["ok"] and not s1["cached"] and s2["cached"] and len(ollama_calls)==1
print("summary ok, cached on 2nd call")
n=len(calls); v1=json.loads(get("/api/status"))["version"]
r=S.run_sync(cfg,store); assert len(calls)==n and r["new"]==0 and fetch_log[-1]==len(FAKE)
assert json.loads(get("/api/status"))["version"]==v1
print("refresh with nothing new: incremental, no Claude calls, version unchanged ->", r["message"])
FAKE.append(dict(msgid="1873000000000000006",thrid="f",date="2026-11-16T15:00:00-05:00",sender="Cone Health <no-reply@myworkday.com>",subject="Interview invitation",body="Please pick a time"))
LABEL["6"]=("interview","Cone Health",None)
r=json.loads(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8099/api/sync",method="POST")).read()); time.sleep(1)
st=json.loads(get("/api/status")); assert st["version"]!=v1 and calls[-1].endswith("6") and len(calls)==n+1
cone=[a for a in json.loads(get("/api/applications")) if a["company"]=="Cone Health"][0]; assert cone["reached"]=="interview"
print("new email -> only that one sent to Claude, version changed ->", st["status"])
if "--serve" in sys.argv:  # visual check: same page + a script that clicks things
    print("SERVING"); sys.stdout.flush(); time.sleep(90)
print("OK")
