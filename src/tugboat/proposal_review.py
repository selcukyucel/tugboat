"""Private proposal reviews. These records never load as policy."""
from __future__ import annotations
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import os
import tempfile
from tugboat import paths, proposal_context as trust
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json, pretty_json, read_json_file

KINDS = {'knowledge', 'decision', 'rule', 'command', 'instruction', 'skill', 'agent', 'hook', 'permission', 'signer', 'authority', 'mcp', 'document', 'requirement'}
FIELDS = {'key', 'source', 'source_revision', 'observation', 'content', 'evidence', 'coverage', 'exceptions', 'confidence_rationale', 'owner', 'resource_kind', 'destination', 'validation', 'adoption', 'enforcement', 'inheritance'}

def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()

def fail(message):
    raise DataError(message)

def plain(value):
    return isinstance(value, str) and bool(value.strip()) and all(c.isprintable() or c == '\n' for c in value)

def relative(value):
    if not plain(value) or not value.isprintable() or '\\' in value or value.startswith('/') or any(x in value.split('/') for x in ('', '.', '..')):
        fail('Use a relative destination without parent paths.')
    return value

def validate(p):
    if not isinstance(p, dict) or set(p) != FIELDS:
        fail('Use the documented proposal fields. Raw evidence inputs are not accepted.')
    for name in ('key', 'source', 'source_revision', 'observation', 'content', 'confidence_rationale', 'owner'):
        value = p[name]
        valid = isinstance(value, str) and bool(value.strip()) and all(c.isprintable() or c in '\n\t' for c in value) if name in ('content', 'observation') else plain(value)
        if not valid:
            fail(f'Proposal {name} must contain text.')
    relative(p['destination'])
    if not isinstance(p['resource_kind'], str) or p['resource_kind'] not in KINDS:
        fail('Unknown resource kind.')
    for name, allowed in [('adoption', {'proposed', 'adopt', 'retire'}), ('enforcement', {'advisory', 'required'}), ('inheritance', {'mandatory', 'default', 'additive'}), ('validation', {'unverified', 'passed', 'failed'})]:
        if not isinstance(p[name], str) or p[name] not in allowed:
            fail(f'Unknown {name}.')
    for name in ('coverage', 'exceptions'):
        if not isinstance(p[name], list) or not all(plain(x) for x in p[name]):
            fail(f'{name} must contain reference labels.')
    if not isinstance(p['evidence'], list):
        fail('Evidence must contain versioned references.')
    for ref in p['evidence']:
        if not isinstance(ref, dict) or set(ref) != {'kind', 'path', 'revision', 'sha256'}:
            fail('Store evidence references only, without private source inputs.')
        if not isinstance(ref['kind'], str) or ref['kind'] not in {'code', 'test', 'document', 'interview'}:
            fail('Unknown evidence kind.')
        relative(ref['path'])
        if not plain(ref['revision']) or not isinstance(ref['sha256'], str) or len(ref['sha256']) != 64 or any(c not in '0123456789abcdef' for c in ref['sha256']):
            fail('Evidence needs a revision and SHA-256 digest.')
    return p

def finding_id(p):
    validate(p)
    return digest([p['source'], p['key']])[:24]

def empty():
    return {'schema': 1, 'findings': {}, 'history': []}

def put(state, proposal):
    key = finding_id(proposal)
    previous = state['findings'].get(key)
    if previous and previous['proposal'] == proposal:
        return key
    revision = previous.get('revision', 1) + 1 if previous else 1
    state['findings'][key] = {'revision': revision, 'proposal': deepcopy(proposal), 'review': 'pending', 'approval': None, 'publication': {'state': 'draft', 'revision': None}}
    state['history'].append({'finding': key, 'event': 'updated' if previous else 'observed', 'fingerprint': digest(proposal), 'revision': revision, 'before': deepcopy(previous), 'after': deepcopy(state['findings'][key])})
    return key

def check_evidence(p, root):
    trust.evidence(p, root)

def check_authority(p, actor, authority):
    authority = trust.refresh(authority)
    if p['source'] != authority['app']:
        fail('The proposal belongs to another registered application.')
    if not isinstance(authority['owners'], dict) or not isinstance(authority['mandatory'], dict):
        fail('The approved proposal policy is invalid.')
    if any(not plain(owner) or not isinstance(grants, list) or not all(plain(x) for x in grants) for owner, grants in authority['owners'].items()):
        fail('Owner authority must list exact destination paths.')
    for destination, value in authority['mandatory'].items():
        if isinstance(value, dict):
            if set(value) != {'content', 'enforcement'} or value['enforcement'] not in ('advisory', 'required'):
                fail('Mandatory parents need separate content and enforcement fields.')
            value = value['content']
        if not plain(destination) or not isinstance(value, str) or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
            fail('Mandatory parents must use content digests.')
    if actor != p['owner'] or p['destination'] not in authority['owners'].get(actor, []):
        fail('The accountable owner lacks authority for this destination.')
    if p['resource_kind'] in {'permission', 'signer', 'authority'} or p['destination'] == 'signers' or p['destination'].split('/')[0] in {'permissions', '.git', '.tugboat'}:
        fail('Permissions, signer trust and authority require separate approval paths.')
    parent = authority['mandatory'].get(p['destination'])
    if parent:
        content = parent['content'] if isinstance(parent, dict) else parent
        enforcement = parent['enforcement'] if isinstance(parent, dict) else 'required'
        if (content != digest(p['content']) or p['adoption'] == 'retire' or p['inheritance'] != 'mandatory' or (enforcement == 'required' and p['enforcement'] != 'required')):
            fail('The proposal conflicts with a mandatory parent requirement.')

def preview(state, key, authority):
    item = state['findings'][key]
    validate(item['proposal'])
    return {'finding': key, 'before': deepcopy(item), 'after': deepcopy(item), 'authority_digest': digest(authority), 'token': digest([key, item, authority])}

def decide(state, key, action, actor, rationale, authority, root, token, *, signature=None):
    if action not in {'approve', 'select', 'reject', 'defer'} or not plain(actor) or not plain(rationale):
        fail('Use a review action, accountable reviewer and rationale.')
    item = state['findings'][key]
    p = validate(item['proposal'])
    identity = digest([key, digest(p), action, actor, rationale, digest(authority)])
    if action == 'approve':
        check_authority(p, actor, authority)
        if Path(root).resolve() != authority.repo.resolve():
            fail('Evidence must belong to the registered application checkout.')
        check_evidence(p, root)
        if p['validation'] != 'passed':
            fail('Unverified or failed guidance cannot establish a requirement.')
        message = trust.request(p, actor, authority)
        trust.verify(message, signature, actor, authority)
    if any(x.get('decision') == identity for x in state['history']):
        if item['review'] == action:
            return
        fail('This decision was superseded. Review it with a new rationale.')
    if token != preview(state, key, authority)['token']:
        fail('The preview changed. Preview and confirm this finding again.')
    before = deepcopy(item)
    item['review'] = action
    item['approval'] = {'request': message, 'signature': signature, 'owner': actor} if action == 'approve' else None
    state['history'].append({'finding': key, 'event': action, 'decision': identity, 'actor': actor, 'rationale': rationale, 'time': datetime.now(timezone.utc).isoformat(), 'before': before, 'after': deepcopy(item)})

def current_review(item, authority, root):
    if item['review'] != 'approve':
        return item['review']
    try:
        p = validate(item['proposal'])
        check_authority(p, item['approval']['owner'], authority)
        pub = item['publication']
        merged = False
        if pub.get('state') == 'merged' and pub.get('verified'):
            fresh = trust.refresh(authority)
            if trust.blob(fresh.clone, fresh.revision, p['destination'], optional=True) == p['content'].encode():
                merged = True
        trust.approved(item, authority, root, merged=merged)
    except (DataError, OSError, KeyError, TypeError):
        return 'stale'
    return 'approve'

def application_status(item, authority):
    return trust.application(item, authority)

def save(path, state):
    if len(pretty_json(state).encode()) > 1024 * 1024:
        fail('Proposal record is too large. Use a separate review store.')
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix='.proposal-')
    try:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(pretty_json(state))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)

def default_store(root=None):
    return paths.tug_home() / 'proposal-review' / digest(str((root or Path.cwd()).resolve()))[:24] / 'review.json'

def private_store(path):
    path = path.absolute()
    if path.resolve().is_relative_to(Path.cwd().resolve()):
        fail('Keep proposal records outside the checkout.')
    if path.is_symlink() or path.parent.is_symlink():
        fail('Proposal storage cannot use symlinks.')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.parent.stat().st_uid != os.getuid() or path.parent.stat().st_mode & 0o077:
        fail('Proposal storage must be private to your account (mode 700).')
    if path.exists() and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077):
        fail('Proposal records must be private to your account (mode 600).')
    return path.resolve()

def _read(store):
    state = read_json_file(store) if store.exists() else empty()
    if not isinstance(state, dict) or set(state) != {'schema', 'findings', 'history'} or state['schema'] != 1:
        fail('Unsupported proposal schema.')
    return state

@contextmanager
def opened(path):
    """Hold the writer lock while a caller reads and saves one private store."""
    import fcntl
    store = private_store(path or default_store())
    lock_path = store.with_suffix('.lock')
    if lock_path.is_symlink():
        fail('Proposal lock cannot be a symlink.')
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield store, _read(store)

def peek(path):
    """Read the store without creating one."""
    path = path or default_store()
    return _read(private_store(path)) if path.exists() or path.is_symlink() else empty()

def _correction(state, source, key, changes):
    """The exported proposal that a correction replaces, with its new version. None if nothing changes."""
    identifier = digest([source, key])[:24]
    item = state['findings'].get(identifier)
    if not item or all(item['proposal'][name] == value for name, value in changes.items()):
        return None
    return identifier, item, validate({**item['proposal'], **changes, 'validation': 'unverified'})

def planned_revision(path, source, key, changes):
    """What `revise` would do, without writing. Returns the ID and whether an approval would be dropped, or None."""
    found = _correction(peek(path), source, key, changes) if changes else None
    return (found[0], found[1]['approval'] is not None) if found else None

def revise(path, source, key, changes):
    """Correct an exported finding. Returns its ID and whether an approval was dropped, or None if nothing changed."""
    path = path or default_store()
    if not changes or not path.exists():
        return None
    with opened(path) as (store, state):
        found = _correction(state, source, key, changes)
        if not found:
            return None
        identifier, item, proposal = found
        approved = item['approval'] is not None
        put(state, proposal)
        save(store, state)
        return identifier, approved

def publish_record(state, key, stage, revision, reference, actor, authority, root, token):
    item = state['findings'][key]
    p = validate(item['proposal'])
    check_authority(p, actor, authority)
    if stage not in {'submitted', 'merged'}:
        fail('Use a submitted or merged publication stage.')
    publication = trust.publication(authority, p, stage, revision, reference)
    trust.approved(item, authority, root, merged=stage == 'merged')
    if item['approval']['owner'] != actor:
        fail('Only the accountable owner can record publication.')
    if item['publication'] == publication:
        return
    if token != preview(state, key, authority)['token']:
        fail('The preview changed. Preview and confirm this finding again.')
    if stage == 'submitted' and item['publication']['state'] != 'draft':
        fail('A publication can only be submitted from a draft.')
    if stage == 'merged' and (item['publication']['state'] != 'submitted' or item['publication']['reference'] != reference):
        fail('Verify the matching submitted review before recording its merge.')
    before = deepcopy(item)
    item['publication'] = publication
    state['history'].append({'finding': key, 'event': stage, 'actor': actor, 'time': datetime.now(timezone.utc).isoformat(), 'before': before, 'after': deepcopy(item)})

def configure(parser):
    parser.add_argument('--store', type=Path, help='private record file outside the checkout')
    parser.add_argument('--app', type=Path, default=Path('.'), help='registered application checkout')
    commands = parser.add_subparsers(dest='action', required=True)
    add = commands.add_parser('import', help='import or edit a proposal without activating it')
    add.add_argument('file', type=Path)
    commands.add_parser('history', help='show proposal versions and decision history')
    show = commands.add_parser('show', help='show importable proposal JSON')
    show.add_argument('id')
    status = commands.add_parser('status')
    status.add_argument('--evidence-root', type=Path)
    for name in ('preview', 'request', 'review', 'publication'):
        command = commands.add_parser(name)
        command.add_argument('id')
        command.add_argument('--evidence-root', type=Path)
        if name == 'request':
            command.add_argument('--output', required=True, type=Path)
        if name in ('review', 'publication'):
            command.add_argument('--actor', required=True)
        if name == 'review':
            command.add_argument('--decision', choices=('approve', 'select', 'reject', 'defer'), required=True)
            command.add_argument('--rationale', required=True)
            command.add_argument('--signature', type=Path, help='owner signature for an approval request')
        if name == 'publication':
            command.add_argument('--stage', choices=('submitted', 'merged'), required=True)
            command.add_argument('--revision', required=True)
            command.add_argument('--reference', required=True)

def run(args):
    with opened(args.store) as (store, state):
        original_digest = digest(state)
        if args.action == 'import':
            print(put(state, read_json_file(args.file)))
            save(store, state)
        elif args.action == 'show':
            if args.id not in state['findings']:
                fail('Unknown finding ID.')
            print(pretty_json(state['findings'][args.id]['proposal']))
        elif args.action == 'history':
            print(pretty_json(state['history']))
        else:
            app = getattr(args, 'app', Path('.')).resolve()
            root = args.evidence_root or app
            needs_authority = args.action in ('request', 'publication') or (args.action == 'review' and args.decision == 'approve')
            if args.action == 'review' and not needs_authority:
                authority = None
            else:
                try:
                    authority = trust.load(app)
                except DataError:
                    if needs_authority:
                        raise
                    authority = None
            if args.action == 'status':
                for key, item in state['findings'].items():
                    status = application_status(item, authority)
                    print(f"{key}: {current_review(item, authority, root)}; publication: {item['publication']['state']}; application: {status['application']}")
                return 0
            if args.id not in state['findings']:
                fail('Unknown finding ID.')
            item = state['findings'][args.id]
            p = validate(item['proposal'])
            if args.action == 'request':
                check_authority(p, p['owner'], authority)
                check_evidence(p, root)
                message = trust.request(p, p['owner'], authority)
                descriptor = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, 'w') as stream:
                    stream.write(canonical_json(message))
                print('Owner signature request saved. No approval was granted.')
                return 0
            view = preview(state, args.id, authority)
            view['current_review'] = current_review(item, authority, root)
            proposed = deepcopy(state)
            signature = args.signature.read_text() if args.action == 'review' and args.signature else None
            if args.action == 'review':
                decide(proposed, args.id, args.decision, args.actor, args.rationale, authority, root, view['token'], signature=signature)
                view['after'] = proposed['findings'][args.id]
                view['decision'] = {'action': args.decision, 'actor': args.actor, 'rationale': args.rationale}
            elif args.action == 'publication':
                publish_record(proposed, args.id, args.stage, args.revision, args.reference, args.actor, authority, root, view['token'])
                view['after'] = proposed['findings'][args.id]
            print(pretty_json(view))
            if args.action != 'preview':
                try:
                    confirmed = input('Type the finding ID to confirm this record: ').strip()
                except EOFError:
                    confirmed = ''
                if confirmed != args.id:
                    fail('Decision cancelled. No review state changed.')
                private_store(store)
                if not store.exists() or digest(read_json_file(store)) != original_digest:
                    fail('The review store changed. Preview and confirm again.')
                fresh = trust.load(app) if needs_authority else authority
                if args.action == 'review':
                    signature = args.signature.read_text() if args.signature else None
                    decide(state, args.id, args.decision, args.actor, args.rationale, fresh, root, view['token'], signature=signature)
                else:
                    publish_record(state, args.id, args.stage, args.revision, args.reference, args.actor, fresh, root, view['token'])
                save(store, state)
                print('Verified record saved. Active configuration is unchanged.')
    return 0
