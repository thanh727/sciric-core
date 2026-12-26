"""Owner-enrolled role credentials and authenticated, scoped envelopes.

Credentials are external to SQLite. A local administrative enrollment is the
trust root. Peers capable of changing the owner-only files share that authority.
"""

from pathlib import Path
from contextlib import closing
import hashlib
import hmac
import json
import os
import stat

from .store import BASIS, digest, encode, identifier, now, scope_key, utc

ROLES = {"observer","reviewer","owner"}
ACTIONS = {
    "observer":{"lifecycle","candidate","resource","recurrence","exchange_ack","selective_event","artifact_observation","improvement_plan","plugin_observe","patch_candidate"},
    "reviewer":{"validate","reject_validation","advance_capability","accept_regression","accept_package","review_event","artifact_review","plugin_review","patch_review"},
    "owner":{"approve_policy","reject_policy","approve_upgrade","approve_rollback","advance_capability","owner_event","artifact_feedback","plugin_owner"},
}


def _read_key(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1:
            raise ValueError("actor credential must be an owner-only regular file")
        key=stream.read(65)
        if not 32<=len(key)<=64:
            raise ValueError("actor credential requires 32–64 random bytes")
        return key


def enroll(registry, actor, role, scope, bases, credential, *, expires=None):
    if not identifier(actor) or role not in ROLES or not isinstance(bases,list) or not bases or not all(
            isinstance(x,str) and x in BASIS for x in bases):
        raise ValueError("invalid enrollment")
    if role!="observer" and "unverified" in bases:
        raise ValueError("review credentials cannot be enrolled for unverified evidence")
    cutoff=utc(expires) if expires is not None else None
    if cutoff is not None and cutoff<=now():
        raise ValueError("producer expiry must be in the future")
    key_hash=hashlib.sha256(_read_key(credential)).hexdigest()
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM producers WHERE key_hash=?",(key_hash,)).fetchone():
            raise ValueError("credential already enrolled")
        db.execute("INSERT INTO producers VALUES (?,?,?,?,?,1)",
                   (actor,role,scope_key(scope),encode(sorted(set(bases))),key_hash))
        if cutoff is not None:
            db.execute("INSERT INTO producer_validity VALUES (?,?)",(actor,cutoff))
    return {"actor":actor,"role":role,"status":"enrolled"}


def active(db,actor):
    entry=db.execute("""SELECT p.active,v.expires FROM producers p LEFT JOIN producer_validity v ON p.id=v.actor
                        WHERE p.id=?""",(actor,)).fetchone()
    return bool(entry and entry[0] and (entry[1] is None or entry[1]>now()))


def disable(registry,actor):
    if not identifier(actor):
        raise ValueError("opaque producer name required")
    with registry.connection() as db:
        updated=db.execute("UPDATE producers SET active=0 WHERE id=? AND active=1",(actor,)).rowcount
    return {"status":"revoked" if updated else "inactive"}


def sign(record, credential):
    """Authenticate the exact canonical descriptor with the enrolled actor key."""
    return hmac.new(_read_key(credential),encode(record).encode(),hashlib.sha256).hexdigest()


def envelope(record):
    keys={"schema","actor","id","kind","scope","basis","at","payload"}
    if not isinstance(record,dict) or set(record)!=keys or record.get("schema")!="cee.evidence.v2":
        raise ValueError("expected evidence envelope schema v2")
    if any(not identifier(record[k]) for k in ("actor","id","kind")) or not isinstance(record["basis"],str) or record["basis"] not in BASIS:
        raise ValueError("invalid evidence identity or provenance")
    scope_key(record["scope"])
    if utc(record["at"])>now():
        raise ValueError("future evidence timestamp")
    if not isinstance(record["payload"],dict) or len(encode(record).encode())>8192:
        raise ValueError("invalid bounded evidence payload")


def authenticate(db, record, signature, secret):
    envelope(record)
    row=db.execute("""SELECT p.role,p.scope,p.bases,p.key_hash,p.active,v.expires FROM producers p
                   LEFT JOIN producer_validity v ON p.id=v.actor WHERE p.id=?""",(record["actor"],)).fetchone()
    if row is None or not row[4] or record["kind"] not in ACTIONS[row[0]] or (row[5] is not None and row[5]<=now()):
        raise ValueError("actor is not enrolled for this action")
    if row[1]!=scope_key(record["scope"]) or record["basis"] not in json.loads(row[2]):
        raise ValueError("evidence is outside producer enrollment")
    if not hmac.compare_digest(row[3],hashlib.sha256(secret).hexdigest()):
        raise ValueError("credential does not match enrollment")
    calculated=hmac.new(secret,encode(record).encode(),hashlib.sha256).hexdigest()
    if not isinstance(signature,str) or not hmac.compare_digest(signature,calculated):
        raise ValueError("evidence authentication failed")
    return row[0]


def append(db, record, *, identity=None):
    """Append only after a trusted interface verifies provenance and payload."""
    identity=identity or digest([record["actor"],record["id"],record["kind"]])
    from .selective import coverage
    compact=coverage(record)
    kind="eligibility_coverage" if compact is not None else record["kind"]
    payload=encode(compact if compact is not None else record["payload"])
    material=digest({k:v for k,v in record.items() if k!="at"})
    prior=db.execute("SELECT payload_digest,seq FROM receipts_v2 WHERE identity=?",(identity,)).fetchone()
    if prior:
        if prior[0]!=material:
            raise ValueError("same evidence identity has conflicting content")
        return {"status":"duplicate","sequence":prior[1],"identity":identity}
    seq=db.execute("""INSERT INTO evidence(identity,scope,kind,basis,actor,at,payload) VALUES (?,?,?,?,?,?,?)
                       RETURNING seq""",(identity,scope_key(record["scope"]),kind,record["basis"],
                           record["actor"],utc(record["at"]),payload)).fetchone()[0]
    db.execute("INSERT INTO receipts_v2 VALUES (?,?,?,?)",(identity,material,"accepted",seq))
    return {"status":"recorded","sequence":seq,"identity":identity}
