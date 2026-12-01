"""Read-only DingTalk entry points for a user-configured workspace."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import shutil
import subprocess
import sys
from types import SimpleNamespace

DEFAULT_WORKSPACE = Path.cwd()

def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))

def config_for(workspace):
    root = workspace / 'work/dingtalk/monitor'
    return root, json.loads((root / 'config.json').read_text(encoding='utf-8-sig'))

def status(workspace):
    root, cfg = config_for(workspace)
    result = {'read_at': datetime.now(timezone.utc).isoformat(), 'workspace': str(workspace),
              'dws_exists': Path(cfg['dws']).is_file() or bool(shutil.which(cfg['dws'])), 'mode': cfg.get('mode'), 'files': {}}
    for name in ('status.json', 'background-status.json', 'group-status.json', 'records-status.json'):
        p = root / name
        if not p.exists():
            result['files'][name] = {'missing': True}; continue
        value = json.loads(p.read_text(encoding='utf-8-sig'))
        if name == 'group-status.json':
            from collections import Counter
            value = {'updated_at': value.get('updated_at'), 'states': dict(Counter(x.get('state') for x in value.get('groups', [])))}
        result['files'][name] = value
    db = root / 'events.sqlite'
    if db.exists():
        connection = sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
        try:
            result['message_counts'] = dict(connection.execute('SELECT state,count(*) FROM messages GROUP BY state'))
            result['batch_counts'] = dict(connection.execute('SELECT state,count(*) FROM batches GROUP BY state'))
        finally: connection.close()
    base = workspace / 'Daily chatlog'
    result['entrypoints'] = {'problems': str(base / '\u95ee\u9898\u8bb0\u5f55/README.md'),
                            'personal': str(base / '\u4e2a\u4eba\u5de5\u4f5c/README.md'),
                            'workflow': str(base / '_\u540e\u53f0/\u6d41\u7a0b.md'),
                            'processing_rules': str(root / '\u5904\u7406\u89c4\u5219.md')}
    return result

def records(workspace, track, query, limit):
    names = {'problems': '\u95ee\u9898\u8bb0\u5f55', 'personal': '\u4e2a\u4eba\u5de5\u4f5c'}
    hits = []
    for kind in names if track == 'all' else [track]:
        folder = workspace / 'Daily chatlog' / names[kind]
        for path in sorted(folder.glob('*.md')):
            content = path.read_text(encoding='utf-8-sig')
            start = content.casefold().find(query.casefold()) if query else 0
            if start < 0: continue
            hits.append({'track': kind, 'path': str(path.resolve()),
                         'title': content.splitlines()[0] if content else path.stem,
                         'snippet': content[max(0, start-100):start+700]})
    return {'query': query, 'hits_observed': len(hits), 'returned': hits[:limit],
            'truncated': len(hits) > limit, 'scope': 'maintained case Markdown, not exhaustive raw messages'}

def build_command(cfg, args):
    command = [cfg['dws']]
    if args.command == 'recent': command += ['chat', '+recent-conversations', '--limit', '100', '--page-limit', '500']
    elif args.command == 'messages':
        command += ['chat', '+chat-messages', '--conversation-id', args.conversation, '--page-all', '--page-limit', '500']
        if args.sender: command += ['--sender', args.sender]
    elif args.command == 'search':
        command += ['chat', '+search-msg', '--query', args.query, '--page-all']
        if args.conversation: command += ['--groups', args.conversation]
    elif args.command == 'minutes': command += ['minutes', '+list-all', '--page-all', '--limit', '50']
    elif args.command == 'meeting':
        artifacts = 'basic,summary,todos' + (',transcript' if args.transcript else '')
        command += ['minutes', '+detail', '--id', args.id, '--artifacts', artifacts]
    else: raise ValueError('Unsupported API route')
    for name in ('start', 'end'):
        value = getattr(args, name, None)
        if value: command += ['--'+name, value]
    command += ['--profile', cfg['profile'], '--format', 'json']
    return command

def asset(workspace, args):
    root, cfg = config_for(workspace)
    from resources import get_resources
    value = json.dumps([args.conversation, args.message, args.resource, args.type])
    batch_id = hashlib.sha256(value.encode()).hexdigest()[:24]
    ref = {'resourceId': args.resource, 'resourceIdType': args.type}
    event = {'conversation_id': args.conversation, 'message_id': args.message,
             'resourceRefs': [ref], 'content': ''}
    model = SimpleNamespace(ROOT=root, CFG=cfg, NO_WINDOW=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return get_resources(model, {'batch_id': batch_id, 'messages': [{'key': batch_id, 'event': event}]})

def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--workspace', type=Path, default=DEFAULT_WORKSPACE)
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('status')
    rec = sub.add_parser('records'); rec.add_argument('--track', choices=['all','problems','personal'], default='all'); rec.add_argument('--query', default=''); rec.add_argument('--limit', type=int, choices=range(1,101), default=15)
    for name in ('recent','messages','search'):
        s = sub.add_parser(name); s.add_argument('--start'); s.add_argument('--end')
        if name != 'recent': s.add_argument('--conversation', required=(name=='messages'))
        if name == 'messages': s.add_argument('--sender')
        if name == 'search': s.add_argument('--query', required=True)
    sub.add_parser('minutes')
    s = sub.add_parser('meeting'); s.add_argument('--id', required=True); s.add_argument('--transcript', action='store_true')
    s = sub.add_parser('asset'); s.add_argument('--conversation', required=True); s.add_argument('--message', required=True); s.add_argument('--resource', required=True); s.add_argument('--type', choices=['mediaId','fileId'], default='mediaId')
    return p

def main(argv=None):
    args = parser().parse_args(argv); workspace = args.workspace.resolve()
    if args.command == 'status': emit(status(workspace)); return 0
    if args.command == 'records': emit(records(workspace,args.track,args.query,args.limit)); return 0
    if args.command == 'asset': emit(asset(workspace,args)); return 0
    _, cfg = config_for(workspace)
    # Inherit stdout/stderr so partial failure ledgers and exit status stay intact.
    return subprocess.run(build_command(cfg,args), cwd=workspace, stdin=subprocess.DEVNULL,
                          timeout=300, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).returncode

if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    try: raise SystemExit(main())
    except (OSError,ValueError,sqlite3.Error,subprocess.TimeoutExpired) as exc:
        print(type(exc).__name__+': '+str(exc),file=sys.stderr); raise SystemExit(1)
