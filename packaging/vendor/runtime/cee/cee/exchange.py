"""Versioned local CEE/CRO delivery without duplicating authoritative stores."""

from json import loads

from .store import digest, encode, identifier, now, scope_key, utc
from .learning import select_guidance

SCHEMA="cee.cro.exchange.v1"


def outbox(db):
    db.execute("""CREATE TABLE IF NOT EXISTS exchange_peers (
        actor TEXT PRIMARY KEY, scope TEXT NOT NULL
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS exchange_outbox (
        delivery TEXT PRIMARY KEY, scope TEXT, lesson TEXT, revision INTEGER, body TEXT NOT NULL,
        status TEXT NOT NULL, updated TEXT NOT NULL
    ) WITHOUT ROWID""")


def resource_scope(scope):
    key=scope_key(scope)
    if scope["package"]!="cro":
        raise ValueError("CRO exchange requires an exact CRO package scope")
    return key


def publish(registry, scope, *, task_family, environment, facts):
    scoped=resource_scope(scope)
    promoted=[]
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        outbox(db)
        reviewed=select_guidance(db,scope,task_family=task_family,environment=environment,facts=facts,basis="observed")
        for item in reviewed["guidance"]:
            lesson=item["lesson"]
            state=db.execute("SELECT state,revision FROM lessons WHERE id=? AND scope=?",(lesson,scoped)).fetchone()
            if state!=(item["state"],item["revision"]):
                continue
            key=digest([SCHEMA,scoped,lesson,item["revision"],task_family,environment,sorted(set(facts))])
            body={"schema":SCHEMA,"delivery":key,"authority":"CEE","lesson":lesson,"revision":item["revision"],
                  "guidance":item["guidance"],"authority_reference":item["authority_reference"],
                  "applicability":{"task_family":task_family,"environment":environment},"mode":"advisory",
                  "policy_change_authorized":False,"issued_at":now()}
            db.execute("INSERT OR IGNORE INTO exchange_outbox VALUES (?,?,?,?,?,?,?)",
                       (key,scoped,lesson,item["revision"],encode({"body":body,"facts":facts}),"pending",now()))
            saved=db.execute("SELECT body FROM exchange_outbox WHERE delivery=?", (key,)).fetchone()[0]
            promoted.append(loads(saved)["body"])
    return {"schema":SCHEMA,"deliveries":promoted,"conflicting_topics":reviewed["conflicting_topics"]}


def pending(registry,scope,limit=20,*,delivery=None):
    scoped=resource_scope(scope)
    if type(limit) is not int or not 1<=limit<=50 or (delivery is not None and not identifier(delivery)):
        raise ValueError("bounded exchange limit required")
    with registry.connection() as db:
        outbox(db)
        # A recurrence, policy withdrawal or revision is visible on subsequent reconciliation.
        rows=db.execute("""SELECT o.body,o.status,l.state,l.revision,o.revision,o.delivery,o.scope
             FROM exchange_outbox o JOIN lessons l ON l.id=o.lesson WHERE o.scope=?
             AND ((? IS NULL AND o.status IN ('pending','deferred')) OR o.delivery=?)
             ORDER BY o.updated,o.delivery LIMIT ?""",(scoped,delivery,delivery,limit)).fetchall()
        deliver=[]
        for raw,status,state,current,bound,key,_ in rows:
            stored=loads(raw)
            body=stored["body"]
            review=select_guidance(db,scope,**body["applicability"],facts=stored["facts"],basis="observed",limit=50)
            if current!=bound or not any(item["lesson"]==body["lesson"] for item in review["guidance"]):
                deliver.append({"schema":SCHEMA,"delivery":key,"status":"withdrawn","authority":"CEE"})
            else:
                deliver.append(body|{"status":status})
        return deliver


def enroll_peer(registry, actor, scope):
    key=resource_scope(scope)
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        outbox(db)
        producer=db.execute("SELECT scope,role,active FROM producers WHERE id=?", (actor,)).fetchone()
        if producer!=(key,"observer",1):
            raise ValueError("an active, exact-scope observer is required for the resource interface")
        db.execute("INSERT INTO exchange_peers VALUES (?,?)", (actor,key))
    return {"status":"enrolled","protocol":SCHEMA}


def acknowledge(db,row,payload):
    _,identity,scope,_,_,_,at,_=row
    outbox(db)
    if row[4]!="observed" or db.execute(
        "SELECT 1 FROM exchange_peers WHERE actor=? AND scope=?", (row[5],scope)
    ).fetchone() is None:
        return "exchange_peer_not_enrolled"
    key=payload["delivery"]
    acknowledgement=payload["acknowledgement"]
    prior=db.execute("SELECT status FROM exchange_outbox WHERE delivery=? AND scope=?",(key,scope)).fetchone()
    if prior is None:
        return "exchange_unknown_delivery"
    if prior[0] in ("accepted","rejected","duplicate") and prior[0]!=acknowledgement:
        return "exchange_terminal_unchanged"
    db.execute("UPDATE exchange_outbox SET status=?,updated=? WHERE delivery=?",(acknowledgement,at,key))
    return "exchange_"+acknowledgement


def cro_candidate(item, at):
    """Map a CEE local reference into CRO's existing explicit evidence workflow."""
    if (not isinstance(item,dict) or item.get("schema")!=SCHEMA or item.get("authority")!="CEE"
        or not identifier(item.get("delivery")) or item.get("policy_change_authorized") is not False
        or item.get("status")=="withdrawn"):
        raise ValueError("invalid or withdrawn resource guidance")
    return dict(schema=1,evidence_key="cee-"+item["delivery"],at=utc(item.get("issued_at",at)),stage="candidate_observation",capability="learning",
                expected_benefit="unknown",risk="unknown",validation="acceptance_review",independent_verified=False,
                owner_authorized=False,recommendation_outcome="unobservable")
