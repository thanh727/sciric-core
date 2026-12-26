"""Codex foreground and local scripting entry points for both Builders."""

import os
from pathlib import Path

from . import builder, builder_release, builder_research


def commands(root):
    command = root.add_parser('builder', help='Build and verify a new skill or plugin')
    actions = command.add_subparsers(dest='builder_action', required=True)
    actions.add_parser('begin').add_argument('descriptor')
    actions.add_parser('status').add_argument('run')
    for action in ('raw','research','design','implement','review','defer','test','package','install'):
        sub = actions.add_parser(action)
        sub.add_argument('run')
        sub.add_argument('descriptor')
    actions.add_parser('recover').add_argument('run')
    orchestration = actions.add_parser('orchestrate')
    orchestration.add_argument('run')
    orchestration.add_argument('descriptor')
    actions.add_parser('cancel').add_argument('run')
    inventory = actions.add_parser('discover')
    inventory.add_argument('workspace')
    inventory.add_argument('--home', default=os.environ.get('CODEX_HOME',str(Path.home()/'.codex')))
    context = actions.add_parser('context')
    context.add_argument('workspace')
    context.add_argument('--home', default=os.environ.get('CODEX_HOME',str(Path.home()/'.codex')))
    context.add_argument('--thread', default=os.environ.get('CODEX_THREAD_ID'))
    context.add_argument('--cursor')


def run(registry, args, read):
    action = args.builder_action
    if action == 'begin':
        return builder.begin(registry, read(args.descriptor))
    if action == 'status':
        return builder.status(registry,args.run)
    if action == 'discover':
        workspace = builder.exact_directory(args.workspace)
        home = builder.exact_directory(args.home)
        return builder_research.inventory(workspace,home)
    if action == 'context':
        return builder_research.context(registry,args.workspace,args.home,args.thread,
                                        read(args.cursor) if args.cursor else None)
    if action == 'cancel':
        from . import builder_orchestration
        return builder_orchestration.cancel(registry,args.run)
    if action == 'orchestrate':
        from . import builder_orchestration
        return builder_orchestration.run(registry,args.run,read(args.descriptor))
    if action in {'install','recover'}:
        return (builder_release.install(registry,args.run,read(args.descriptor)) if action == 'install'
                else builder_release.recover(registry,args.run))
    return builder.advance(registry,args.run,action,read(args.descriptor))
