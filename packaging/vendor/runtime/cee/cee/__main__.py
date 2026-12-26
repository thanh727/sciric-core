"""Command-line access to the local CEE receipt registry."""

import argparse
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys

from . import capability, cro, cro008, exchange, improvement, intake, learning, native, patches, plugin_events, revision, selective, service, trust, upgrade
from .store import scope_key
from .observe import project, reconcile
from .registry import Registry, SCOPE
from .spool import drain


def descriptor(path, limit=65536):
    if path=="-":
        data=sys.stdin.buffer.read(limit+1)
    else:
        with Path(path).open("rb") as stream:
            data=stream.read(limit+1)
    if len(data)>limit:
        raise ValueError("descriptor exceeds the bounded input limit")
    return json.loads(data)


def scope(path):
    value=descriptor(path)
    scope_key(value)
    return value


def extended(commands):
    def add(name,*arguments):
        command=commands.add_parser(name)
        for field in arguments:
            command.add_argument(field)
        return command

    producer=add("enroll","actor","role","scope","credential")
    producer.add_argument("--basis",action="append",required=True)
    producer.add_argument("--expires")
    add("revoke-producer","actor")
    add("sign","envelope","credential")
    add("submit","delivery","credential")
    add("enroll-spool","name","path","actor","scope").add_argument("--scheduled-key")
    add("drain-signed","name","credential").add_argument("--limit",type=int,default=128)
    add("enroll-native","name","actor","scope","thread","credential")
    add("native-observe","name","notification","credential").add_argument("--basis",default="observed")
    add("enroll-cro","name","database","workspace","scope").add_argument("--exclude",action="append",default=[])
    add("poll","name").add_argument("--limit",type=int,default=256)
    learn=add("learn")
    learn.add_argument("--limit",type=int,default=256)
    for name in ("guidance","exchange-publish"):
        command=add(name,"scope","family","environment")
        command.add_argument("--fact",action="append",default=[])
        if name=="guidance":
            command.add_argument("--basis",default="observed")
            command.add_argument("--limit",type=int,default=20)
    add("capability-history","lesson").add_argument("--limit",type=int,default=40)
    add("exchange-enroll","actor","scope")
    pending=add("exchange-pending","scope")
    pending.add_argument("--limit",type=int,default=20)
    pending.add_argument("--delivery")
    add("exchange-to-cro","delivery")
    add("cro008-sign-delivery","actor","delivery","credential")
    add("cro008-accept","delivery","credential")
    reference=add("cro008-reference","scope","actor","credential","lesson","policy","task_family","environment")
    reference.add_argument("--basis",default="observed")
    reference.add_argument("--fact",action="append",default=[])
    add("cro008-verify-reference","scope","delivery","credential","policy").add_argument("--basis",default="observed")
    history=add("revision-history","scope","artifact")
    history.add_argument("--basis",default="observed")
    history.add_argument("--limit",type=int,default=20)
    improvements=add("improvements","scope")
    improvements.add_argument("--basis",default="observed")
    improvements.add_argument("--limit",type=int,default=20)
    add("workspace-opt-out","workspace")
    add("workspace-opt-in","workspace")
    grant=add("plugin-grant","actor","scope","project","expires")
    grant.add_argument("--allow",action="append",required=True)
    add("plugin-revoke","actor")
    patch=add("patch-candidates","scope")
    patch.add_argument("--basis",default="observed")
    patch.add_argument("--limit",type=int,default=20)
    add("plugin-submit","delivery","credential")
    resolve=add("plugin-guidance","scope","project","session","task","family","environment")
    resolve.add_argument("--fact",action="append",default=[])
    resolve.add_argument("--basis",default="observed")
    resolve.add_argument("--limit",type=int,default=10)
    add("health")
    add("tick")
    add("pause")
    add("resume")
    add("retention").add_argument("days",type=int)
    add("report","day").add_argument("--publish",action="store_true")
    add("stage","candidate","target")
    add("activate","target","manifest","scope")
    add("rollback","target","transaction","scope")
    from . import builder_cli, evolution_cli
    evolution_cli.commands(commands,learn)
    builder_cli.commands(commands)


def run_extended(registry, args):
    from datetime import datetime, timezone

    command=args.command
    if command == "builder":
        from . import builder_cli
        return builder_cli.run(registry, args, descriptor)
    if command in ('target','evolve','suggestions') or command=='learn' and args.learning_action:
        from . import evolution_cli
        return evolution_cli.run(registry,args,descriptor)
    if command=="enroll":
        return trust.enroll(registry,args.actor,args.role,scope(args.scope),args.basis,args.credential,expires=args.expires)
    if command=="revoke-producer":
        return trust.disable(registry,args.actor)
    if command in ("sign","submit"):
        if command=="sign":
            record=descriptor(args.envelope,8192)
            trust.envelope(record)
            intake.check_payload(record["kind"],record["payload"])
            return {"envelope":record,"signature":trust.sign(record,args.credential)}
        signed=descriptor(args.delivery,16384)
        intake.fixed(signed,("envelope","signature"))
        return intake.receive(registry,signed["envelope"],signed["signature"],args.credential)
    if command=="enroll-spool":
        return intake.enroll_spool(registry,args.name,args.path,args.actor,scope(args.scope),
                                   scheduled_key=args.scheduled_key)
    if command=="drain-signed":
        return intake.drain_signed(registry,args.name,args.credential,args.limit)
    if command=="enroll-native":
        return native.enroll_thread(registry,args.name,args.actor,scope(args.scope),args.thread,args.credential)
    if command=="native-observe":
        return native.receive_notification(registry,args.name,descriptor(args.notification,262144),args.credential,args.basis)
    if command=="enroll-cro":
        return cro.enroll_cro(registry,args.name,args.database,args.workspace,scope(args.scope),
                              excluded_paths=args.exclude)
    if command=="poll":
        return cro.poll(registry,args.name,datetime.now(timezone.utc),args.limit)
    if command=="learn":
        return learning.process(registry,args.limit)
    if command in ("guidance","exchange-publish"):
        options=dict(task_family=args.family,environment=args.environment,facts=args.fact)
        if command=="guidance":
            return learning.guidance(registry,scope(args.scope),**options,basis=args.basis,limit=args.limit)
        return exchange.publish(registry,scope(args.scope),**options)
    if command=="capability-history":
        return capability.history(registry,args.lesson,args.limit)
    if command=="exchange-enroll":
        return exchange.enroll_peer(registry,args.actor,scope(args.scope))
    if command=="exchange-pending":
        return exchange.pending(registry,scope(args.scope),args.limit,delivery=args.delivery)
    if command=="exchange-to-cro":
        from .store import now
        return exchange.cro_candidate(descriptor(args.delivery),now())
    if command=="cro008-sign-delivery":
        payload=descriptor(args.delivery)
        intake.fixed(payload,("id","evidence"))
        return cro008.sign_delivery(args.actor,payload["id"],payload["evidence"],args.credential)
    if command=="cro008-accept":
        return cro008.accept(registry,descriptor(args.delivery),args.credential)
    if command=="cro008-reference":
        return cro008.return_reference(registry,scope(args.scope),actor=args.actor,credential=args.credential,
                                       lesson=args.lesson,policy=args.policy,task_family=args.task_family,
                                       environment=args.environment,facts=args.fact,basis=args.basis)
    if command=="cro008-verify-reference":
        return {"validated":cro008.verify_reference(registry,descriptor(args.delivery),args.credential,
                                                   scope=scope(args.scope),policy=args.policy,basis=args.basis)}
    if command=="revision-history":
        return revision.timeline(registry,scope(args.scope),args.basis,args.artifact,args.limit)
    if command=="improvements":
        return improvement.pending(registry,scope(args.scope),args.basis,args.limit)
    if command in ("workspace-opt-out","workspace-opt-in"):
        return selective.opt_out(registry,args.workspace,disabled=command=="workspace-opt-out")
    if command=="plugin-grant":
        return plugin_events.grant(registry,args.actor,scope(args.scope),args.project,args.expires,args.allow)
    if command=="patch-candidates":
        return patches.describe(registry,scope(args.scope),args.basis,args.limit)
    if command=="plugin-revoke":
        return plugin_events.revoke(registry,args.actor)
    if command=="plugin-submit":
        delivery=descriptor(args.delivery)
        intake.fixed(delivery,("envelope","signature"))
        return plugin_events.submit(registry,delivery["envelope"],delivery["signature"],args.credential)
    if command=="plugin-guidance":
        return plugin_events.resolve(registry,scope(args.scope),args.project,args.session,args.task,args.family,
                                     args.environment,args.fact,basis=args.basis,limit=args.limit)
    if command=="health":
        return service.health(registry)
    if command=="tick":
        return service.tick(registry)
    if command in ("pause","resume"):
        return service.control(registry,"paused",command=="pause")
    if command=="retention":
        return service.control(registry,"retention_days",args.days)
    if command=="report":
        day=date.fromisoformat(args.day)
        if args.publish:
            return service.publish_report(registry,day)
        with registry.connection() as db:
            return service.daily(db,day)
    if command=="stage":
        return upgrade.stage(registry,args.candidate,args.target)
    if command=="activate":
        return upgrade.activate(registry,args.target,args.manifest,scope(args.scope))
    if command=="rollback":
        return upgrade.rollback(registry,args.target,args.transaction,scope(args.scope))
    raise ValueError("unknown operation")


def main():
    parser = argparse.ArgumentParser(prog="python3 -m cee")
    parser.add_argument("--state", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("record", help="Record one structured receipt from stdin")
    query = commands.add_parser("receipts", help="Read recent receipts in one exact scope")
    for key in SCOPE:
        query.add_argument(key)
    query.add_argument("--limit", type=int, default=20)
    observe = commands.add_parser("observe", help="Import an enrolled lifecycle delivery from stdin")
    for key in ("workspace", "runtime_version", "source_digest"):
        observe.add_argument(key)
    observe.add_argument("--snapshot-thread")
    spool = commands.add_parser("drain", help="Incrementally import an enrolled private spool")
    spool.add_argument("path")
    for key in ("workspace", "runtime_version", "source_digest"):
        spool.add_argument(key)
    extended(commands)
    args = parser.parse_args()
    try:
        if args.command == "record":
            data = sys.stdin.buffer.read(4097)
            if len(data) > 4096:
                raise ValueError("Receipt exceeds 4096 bytes")
            result = Registry(args.state).record(json.loads(data))
        elif args.command == "drain":
            result = drain(
                Registry(args.state), args.path, workspace=args.workspace,
                runtime_version=args.runtime_version, source_digest=args.source_digest,
            )
        elif args.command == "observe":
            data = sys.stdin.buffer.read(262145)
            if len(data) > 262144:
                raise ValueError("Lifecycle delivery exceeds 256 KiB")
            delivery = json.loads(data)
            options = {
                key: getattr(args, key)
                for key in ("workspace", "runtime_version", "source_digest")
            }
            if args.snapshot_thread:
                if not isinstance(delivery, list):
                    raise ValueError("Expected a scoped turn snapshot list")
                receipts = list(reconcile(delivery, args.snapshot_thread, **options))
            else:
                if not isinstance(delivery, dict):
                    raise ValueError("Expected a notification object")
                receipts = [project(delivery.get("method"), delivery.get("params"), **options)]
            registry = Registry(args.state)
            result = [registry.record(receipt) for receipt in receipts]
        elif args.command=="receipts":
            exact = [getattr(args, key) for key in SCOPE]
            result = Registry(args.state).receipts(exact, args.limit)
        else:
            result = run_extended(Registry(args.state),args)
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError, RuntimeError) as error:
        parser.exit(2, f"cee: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
