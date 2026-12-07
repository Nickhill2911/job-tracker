import json, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from tracker.rules import prefilter, postcheck, company_from_sender
from tracker.classify import OllamaClassifier, RulesFirst

def E(sender, subject, body=""):
    return dict(sender=sender, subject=subject, body=body, date="2026-11-16T10:00:00-05:00")

def test_alerts_are_skipped_instantly():
    for e in [E("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "Data Analyst: Acme and 29 more"),
              E("Indeed <alert@indeed.com>", "New jobs for Data Analyst"),
              E("Glassdoor <noreply@glassdoor.com>", "Top job picks for you"),
              E("Acme <talent@acme.com>", "Acme is hiring"),
              E("Some Site <hello@site.com>", "15 new jobs matching your search")]:
        assert prefilter(e)["category"] == "not_job", e["subject"]

def test_real_application_mail_goes_to_model():
    for e in [E("Workday <no-reply@myworkday.com>", "Thank you for applying to Cone Health"),
              E("Jane Doe <jane@baptist.org>", "Next steps - phone screen"),
              E("Stripe <no-reply@greenhouse.io>", "Interview invitation"),
              E("Acme Careers <careers@acme.com>", "Thank you for your interest in Acme")]:
        assert prefilter(e) is None, e["subject"]

def test_linkedin_easy_apply():
    r = prefilter(E("LinkedIn <jobs-noreply@linkedin.com>", "Nikhil, your application was sent to EnableComp"))
    assert r["category"] == "applied" and r["company"] == "EnableComp"

def test_rejection_safety_net():
    e = E("Acme <no-reply@myworkday.com>", "Thank you for applying",
          "Thank you for applying. After careful review, we have decided to move forward with other candidates.")
    assert postcheck(e, {"category": "applied", "company": "Acme", "role": None, "confidence": .9})["category"] == "rejected"

def test_confirmation_rescue_and_sender_company():
    e = E("Baptist Health Careers <careers@baptist.org>", "Thank you for applying")
    r = postcheck(e, {"category": "not_job", "company": None, "role": None, "confidence": .6})
    assert r["category"] == "applied" and r["company"] == "Baptist Health"
    assert company_from_sender(E("Amazon Recruiting <no-reply@amazon.com>", "")) == "Amazon"
    assert company_from_sender(E("Workday <no-reply@myworkday.com>", "")) is None

def test_ollama_classifier_uses_schema_and_cleans_output():
    seen = {}
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            out = {"message": {"content": json.dumps({"category": "interview", "company": "Stripe", "role": "null",
                                                      "confidence": 0.9, "reason": "invite"})}}
            self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(out).encode())
        def log_message(self, *a): pass
    srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.handle_request, daemon=True).start()
    clf = RulesFirst(OllamaClassifier(f"http://127.0.0.1:{srv.server_port}", "qwen2.5:7b"), "qwen2.5:7b")
    r = clf.classify(E("Stripe <no-reply@greenhouse.io>", "Interview invitation", "Pick a time"))
    assert seen["format"]["properties"]["category"]["enum"][0] == "applied" and seen["options"]["temperature"] == 0
    assert r["category"] == "interview" and r["company"] == "Stripe" and r["role"] is None and r["_by"] == "qwen2.5:7b"
    assert clf.stats == {"rules": 0, "model": 1}
