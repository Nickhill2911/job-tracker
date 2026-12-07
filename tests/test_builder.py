from tracker.builder import build

def E(date, cat, company, role=None, thr=None, sender="no-reply@myworkday.com", conf=0.9):
    return dict(date=date+"T10:00:00-05:00", category=cat, company=company, role=role, thrid=thr, sender=sender, confidence=conf)

def test_dedupe_and_stages():
    emails = [
        E("2026-09-01","applied","Amazon.com Services LLC","Data Analyst (Remote) - R12345"),
        E("2026-09-01","applied","Amazon","Data Analyst"),                    # duplicate confirmation
        E("2026-09-05","screening","Amazon",None),                            # OA, no title
        E("2026-09-12","interview","Amazon","Data Analyst II"),               # title phrased differently
        E("2026-09-02","applied","Stripe","Software Engineer", thr="t1", sender="no-reply@greenhouse.io"),
        E("2026-09-20","rejected","Stripe",None, thr="t1"),
        E("2026-09-03","applied","Stripe","Data Engineer"),                   # different role = separate app
        E("2026-09-04","not_job","LinkedIn","Data Analyst"),                  # job alert ignored
        E("2026-09-06","other_job","Unknown Co",None),                        # never creates an app
        E("2026-09-07","interview","Acme Inc","Product Analyst"),             # no confirmation in window
        E("2026-09-08","applied","Lowconf","X", conf=0.2),                    # low confidence ignored
    ]
    apps = {(a["company"], a["role"]): a for a in build(emails)}
    assert len(apps) == 4, apps.keys()
    amz = apps[("Amazon.com Services LLC","Data Analyst (Remote) - R12345")]
    assert amz["reached"] == "interview" and amz["emails"] == 4 and not amz["rejected"]
    st = apps[("Stripe","Software Engineer")]
    assert st["rejected"] and st["reached"] == "applied" and st["source"] == "Greenhouse"
    assert apps[("Stripe","Data Engineer")]["emails"] == 1
    assert apps[("Acme Inc","Product Analyst")]["reached"] == "interview"

def test_reapply_after_long_gap_is_new():
    emails = [E("2026-03-01","applied","Meta","Data Scientist"), E("2026-03-10","rejected","Meta","Data Scientist"),
              E("2026-08-01","applied","Meta","Data Scientist")]
    assert len(build(emails)) == 2

def test_role_not_stated_merges_with_titled_confirmation():
    emails = [E("2026-11-14","applied","Baptist Health",None), E("2026-11-14","screening","Baptist Health",None),
              E("2026-11-14","applied","Baptist Health","Clinical Systems Analyst I"),
              E("2026-11-16","rejected","Baptist Health","Clinical Systems Analyst I")]
    apps = build(emails)
    assert len(apps) == 1 and apps[0]["role"] == "Clinical Systems Analyst I" and apps[0]["emails"] == 4
    assert [e["stage"] for e in apps[0]["events"]] == ["applied","screening","applied","rejected"]
