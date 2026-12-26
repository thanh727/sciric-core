"""Selective learning commands attached to the existing CEE CLI."""

from . import component, discovery, evolution, native_release, orchestration, semantic, targets, topic_history, topics


def commands(root, learn):
    def add(group, command, *names):
        parser = group.add_parser(command)
        for name in names:
            parser.add_argument(name)
        return parser

    manage = root.add_parser('target', help='Manage explicitly selected capabilities').add_subparsers(dest='action', required=True)
    add(manage, 'list')
    add(manage, 'add', 'configuration')
    add(manage, 'mode', 'target', 'mode')
    for operation in ('status','history','pause','resume','remove'):
        add(manage, operation, 'target')
    operations = learn.add_subparsers(dest='learning_action')
    add(operations, 'bind', 'target', 'topic', 'branch', 'session').add_argument('--scope')
    topic = add(operations, 'topic', 'target', 'topic', 'branch')
    mode = topic.add_mutually_exclusive_group(required=True)
    mode.add_argument('--full',action='store_true')
    mode.add_argument('--incremental',action='store_true')
    topic.add_argument('--batch',type=int,default=128)
    add(operations, 'status', 'target', 'topic', 'branch')
    add(operations,'discover','target','workspace','marketplace','codex_home')
    add(operations,'discovery-status')
    start=add(operations,'start','workspace')
    start.add_argument('thread',nargs='?')
    start.add_argument('--target')
    start.add_argument('--ticket')
    start.add_argument('--full',action='store_true')
    start.add_argument('--foreground',action='store_true')
    start.add_argument('--work',choices=sorted(semantic.MEANINGFUL))
    add(operations,'next','run')
    earlier=add(operations,'earlier','run','turn')
    earlier.add_argument('--after')
    earlier.add_argument('--offset',type=int,default=0)
    add(operations,'record','run','receipt')
    add(operations,'abandon','run')
    add(operations,'semantic-status')
    add(operations,'reconcile','target')
    history = add(operations,'history','target','topic','branch','workspace','thread')
    history.add_argument('--export')
    history.add_argument('--complete-export',action='store_true')
    history.add_argument('--refresh',action='store_true')
    history.add_argument('--client',choices=('cli','desktop'),default='cli')
    consolidate = add(operations,'consolidate','target')
    consolidate.add_argument('--source-target')
    consolidate.add_argument('--lesson')
    consolidate.add_argument('--applicability')
    add(root,'suggestions','target')
    change = root.add_parser('evolve',help='Validate an isolated source candidate').add_subparsers(dest='action',required=True)
    add(change,'propose','target','lesson').add_argument('--version')
    add(change,'plan','target','proposal','edits')
    add(change,'bind-lesson','target','lesson','paths','reference')
    add(change,'adopt','candidate','commit')
    add(change,'policy','target','configuration')
    add(change,'test-profile','target','configuration')
    add(change,'queue','target')
    add(change,'promote','candidate').add_argument('--release-window',action='store_true',required=True)
    add(change,'restore','candidate').add_argument('--release-window',action='store_true',required=True)
    for operation in ('build','status','inheritance','activate','rollback'):
        add(change,operation,'candidate')


def run(registry, args, read):
    if args.command == 'target':
        if args.action == 'add':
            return targets.add(registry,read(args.configuration))
        if args.action in ('mode','pause','resume','remove'):
            return targets.change(registry,args.target,args.action,getattr(args,'mode',None))
        with registry.connection() as db:
            if args.action == 'list':
                return targets.list_targets(db)
            return (targets.history if args.action == 'history' else targets.status)(db,args.target)
    if args.command == 'learn':
        action = args.learning_action
        if action == 'bind':
            return topics.bind(registry,args.target,args.topic,args.branch,args.session,
                               scope=read(args.scope) if args.scope else None)
        if action == 'topic':
            return topics.learn(registry,args.target,args.topic,args.branch,full=args.full,limit=args.batch)
        if action == 'discover':
            return discovery.configure(registry,args.target,args.workspace,args.marketplace,args.codex_home)
        if action == 'discovery-status':
            with registry.connection() as db:
                return discovery.status(db)
        if action == 'start':
            import os
            thread=args.thread or (os.environ.get('CODEX_THREAD_ID') if args.foreground else None)
            return semantic.start(registry,args.workspace,thread,target=args.target,ticket=args.ticket,
                                  full=args.full,foreground=args.foreground,work=args.work)
        if action == 'next':
            return semantic.window(registry,args.run)
        if action == 'earlier':
            return semantic.earlier(registry,args.run,args.turn,after=args.after,offset=args.offset)
        if action == 'record':
            return semantic.record(registry,args.run,read(args.receipt))
        if action == 'abandon':
            return semantic.abandon(registry,args.run)
        if action == 'semantic-status':
            with registry.connection() as db:
                return semantic.status(db)
        if action == 'reconcile':
            with registry.connection() as db:
                return discovery.reconciliation(db,args.target)
        if action == 'history':
            from pathlib import Path
            import os
            from scripts.deploy_macos import CLI, DESKTOP
            selected = (args.target,args.topic,args.branch)
            if args.export:
                return topic_history.import_export(registry,selected,args.workspace,args.thread,args.export,
                                                   complete=args.complete_export,refresh=args.refresh)
            if args.complete_export:
                raise ValueError('--complete-export requires an authorized export')
            home = Path(os.environ.get('CODEX_HOME',Path.home()/'.codex')).resolve(strict=True)
            topic_history.metadata(registry,selected,args.workspace,args.thread)
            with topic_history.RPC(DESKTOP,args.workspace,home) as check:
                semantic.initialize(check)
                semantic.verified_topic(check,args.workspace,args.thread)
            return topic_history.native(registry,selected,args.workspace,args.thread,
                                        CLI if args.client == 'cli' else DESKTOP,home,refresh=args.refresh)
        if action == 'consolidate':
            return topics.consolidate(registry,args.target,source_target=args.source_target,
                                      lesson=args.lesson,applicability=args.applicability)
        with registry.connection() as db:
            return topics.status(db,args.target,args.topic,args.branch)
    if args.command == 'suggestions':
        from .improvement import pending
        with registry.connection() as db:
            row = targets.status(db,args.target)
            queued = evolution.opportunities(db,args.target) if row['effective_mode'] == 'evolve' else []
        if row['effective_mode'] == 'off':
            return {'status':'target_off','plans':[]}
        scope = row['descriptor']['scope']
        return {'opportunities':queued,'plans':pending(registry,scope,'observed') + pending(registry,scope,'controlled')}
    if args.action == 'plan':
        return evolution.plan(registry,args.target,args.proposal,read(args.edits))
    if args.action == 'policy':
        return orchestration.configure(registry,args.target,read(args.configuration))
    if args.action == 'test-profile':
        return component.configure(registry,args.target,read(args.configuration))
    if args.action == 'queue':
        with registry.connection() as db:
            return orchestration.status(db,args.target)
    if args.action in ('promote','restore'):
        return (native_release.promote if args.action == 'promote' else native_release.rollback)(registry,args.candidate)
    if args.action == 'propose':
        return evolution.propose(registry,args.target,args.lesson,next_version=args.version)
    if args.action == 'bind-lesson':
        return evolution.bind_lesson(registry,args.target,args.lesson,read(args.paths),args.reference)
    if args.action == 'adopt':
        return evolution.adopt(registry,args.candidate,args.commit)
    if args.action in ('build','activate','rollback'):
        return {'build':evolution.build,'activate':evolution.activate,'rollback':evolution.rollback}[args.action](registry,args.candidate)
    with registry.connection() as db:
        if args.action == 'inheritance':
            return evolution.inheritance(db,args.candidate)
        name, _, _, state, receipt = evolution.load_plan(db,args.candidate)
        return {'target':name,'state':state,'result':receipt}
