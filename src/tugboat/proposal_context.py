"""Trusted inputs and offline signature verification for proposal decisions."""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
from tugboat import bootstrap_source as source, signing, teamcopy
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json, parse_json

POLICY = 'permissions/proposal-review.json'
NAMESPACE = 'tugboat-proposal-review'

def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()

class Authority(dict):
    def __init__(self, data, repo, clone, revision):
        super().__init__(data)
        self.repo, self.clone, self.revision = Path(repo), Path(clone), revision

def blob(repo, revision, path, optional=False):
    rows = [r for r in source.tree(repo, revision, path) if r[0] == path]
    if not rows and optional:
        return None
    if len(rows) != 1 or rows[0][1] != '100644':
        raise DataError('Expected an ordinary tracked file at the reviewed destination.')
    return source.read(repo, 'cat-file', 'blob', rows[0][2], limit=1024 * 1024)

def load(repo):
    repo = Path(repo).resolve()
    ctx = source.context(repo)
    raw = blob(ctx['clone'], ctx['revision'], POLICY)
    policy = parse_json(raw.decode('utf-8'))
    if not isinstance(policy, dict) or set(policy) != {'schema', 'apps'} or policy['schema'] != 1 or not isinstance(policy['apps'], dict):
        raise DataError('The approved Team proposal review policy is invalid.')
    scope = policy['apps'].get(ctx['app'])
    if not isinstance(scope, dict) or set(scope) != {'owners', 'mandatory'}:
        raise DataError('The approved Team policy does not delegate proposal review for this application.')
    signers = blob(ctx['clone'], ctx['revision'], signing.SIGNERS_FILE).decode('utf-8')
    signing.parse_signers(signers)
    return Authority({**scope, 'team': ctx['team'], 'app': ctx['app'],
        'policy_digest': hashlib.sha256(raw).hexdigest(), 'signers': signers},
        repo, ctx['clone'], ctx['revision'])

def refresh(authority):
    if not isinstance(authority, Authority):
        raise DataError('Load authority from the registered application and its approved Team revision.')
    current = load(authority.repo)
    if current != authority:
        raise DataError('Approved Team authority changed. Request a new owner signature.')
    return current

def commit(repo, revision):
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', revision):
        raise DataError('Use the complete immutable Git commit ID for every source revision.')
    if source.revision(repo, revision) != revision:
        raise DataError('The evidence revision is not a commit.')
    return revision

def evidence(p, root):
    root = Path(root).resolve()
    if not p['evidence']:
        raise DataError('Approval requires versioned evidence.')
    revision = commit(root, p['source_revision'])
    if source.revision(root, 'HEAD') != revision:
        raise DataError('The source revision changed. Update and review the proposal again.')
    for ref in p['evidence']:
        version = commit(root, ref['revision'])
        raw = blob(root, version, ref['path'])
        target = root / ref['path']
        if target.is_symlink() or not target.resolve().is_relative_to(root) or not target.is_file():
            raise DataError('Evidence is missing or outside its source repository.')
        if hashlib.sha256(raw).hexdigest() != ref['sha256'] or target.read_bytes() != raw:
            raise DataError('Versioned evidence changed. Update and review the proposal again.')

def destination(authority, p):
    authority = refresh(authority)
    raw = blob(authority.clone, authority.revision, p['destination'], optional=True)
    target = authority.clone / p['destination']
    if target.is_symlink() or not target.resolve().is_relative_to(authority.clone.resolve()):
        raise DataError('The proposal destination is unsafe.')
    live = target.read_bytes() if target.is_file() else None
    if live != raw or (target.exists() and not target.is_file()):
        raise DataError('The destination differs from approved Team content. Resolve it before review.')
    return hashlib.sha256(raw).hexdigest() if raw is not None else None

def request(p, actor, authority):
    authority = refresh(authority)
    return {'schema': 1, 'purpose': NAMESPACE, 'proposal': digest(p),
        'owner': actor, 'authority': digest(authority), 'destination': destination(authority, p)}

def verify(message, signature, actor, authority):
    authority = refresh(authority)
    if not isinstance(signature, str) or len(signature) > 16384 or not signature.startswith('-----BEGIN SSH SIGNATURE-----'):
        raise DataError('Provide the accountable owner SSH signature for this exact request.')
    listed = [s for s in signing.parse_signers(authority['signers']) if s.login == actor]
    if not listed:
        raise DataError('The accountable owner has no approved Team signing key.')
    lines = []
    for signer in listed:
        options = [x for x in signer.options if not x.startswith('namespaces=')]
        lines.append(' '.join([actor, *([','.join(options)] if options else []), signer.key.text]))
    with tempfile.TemporaryDirectory() as folder:
        allowed, proof = Path(folder) / 'allowed', Path(folder) / 'proof.sig'
        allowed.write_text('\n'.join(lines) + '\n')
        proof.write_text(signature)
        try:
            result = subprocess.run(['ssh-keygen', '-Y', 'verify', '-f', str(allowed), '-I', actor,
                '-n', NAMESPACE, '-s', str(proof)], input=canonical_json(message).encode(),
                capture_output=True, timeout=10, env={**os.environ, 'SSH_AUTH_SOCK': ''})
        except (OSError, subprocess.TimeoutExpired) as error:
            raise DataError('Could not verify the owner signature.') from error
    if result.returncode:
        raise DataError('The owner signature does not match this proposal and approved authority.')

def approved(item, authority, root, merged=False):
    if Path(root).resolve() != authority.repo.resolve():
        raise DataError('Evidence must belong to the registered application checkout.')
    p, proof = item['proposal'], item['approval']
    if item['review'] != 'approve' or not proof or p['validation'] != 'passed':
        raise DataError('A current owner approval is required.')
    if not isinstance(proof, dict) or set(proof) != {'owner', 'request', 'signature'} or not isinstance(proof['request'], dict):
        raise DataError('This approval needs a new owner signature. Request and review it again.')
    current = request(p, proof['owner'], authority)
    expected = proof['request']
    if merged:
        current['destination'] = expected['destination']
    if current != expected:
        raise DataError('The proposal, authority or destination changed after approval.')
    evidence(p, root)
    verify(expected, proof['signature'], proof['owner'], authority)

def publication(authority, p, stage, revision, reference):
    token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if not token:
        raise DataError('Publication verification needs GH_TOKEN or GITHUB_TOKEN. Keychain is never used.')
    authority = refresh(authority)
    slug = authority['team'].removeprefix('github.com/')
    if authority['team'] != 'github.com/' + slug or not re.fullmatch(r'https://github[.]com/' + re.escape(slug) + r'/pull/[1-9][0-9]*', reference):
        raise DataError('Use a pull request URL from this approved GitHub Team repository.')
    token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if not token:
        raise DataError('Publication verification needs GH_TOKEN or GITHUB_TOKEN. Keychain is never used.')
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, 'GH_TOKEN': token, 'GH_CONFIG_DIR': folder, 'GH_HOST': 'github.com', 'GH_PROMPT_DISABLED': '1', 'GIT_TERMINAL_PROMPT': '0'}
        try:
            result = subprocess.run(['gh', 'pr', 'view', reference, '--repo', slug, '--json',
                'state,headRefOid,mergeCommit,baseRefName,url'], capture_output=True, text=True, timeout=30, env=env)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise DataError('Could not verify the pull request with gh.') from error
    if result.returncode:
        raise DataError('GitHub did not verify this publication. Fetch its revision and retry.')
    record = parse_json(result.stdout)
    if not isinstance(record, dict) or (stage == 'merged' and not isinstance(record.get('mergeCommit'), dict)):
        raise DataError('GitHub returned an invalid publication record.')
    actual = record.get('headRefOid') if stage == 'submitted' else (record.get('mergeCommit') or {}).get('oid')
    if (record.get('state') != ('OPEN' if stage == 'submitted' else 'MERGED')
            or record.get('url') != reference or record.get('baseRefName') != 'main' or actual != revision):
        raise DataError('The publication does not match the verified pull request state and revision.')
    commit(authority.clone, revision)
    if blob(authority.clone, revision, p['destination']) != p['content'].encode():
        raise DataError('The published destination does not contain the approved proposal.')
    if stage == 'merged':
        ancestor = subprocess.run(['git', '-C', str(authority.clone), 'merge-base', '--is-ancestor', revision, authority.revision], capture_output=True)
        if ancestor.returncode:
            raise DataError('The merged revision is not in approved Team history.')
    return {'state': stage, 'revision': revision, 'reference': reference, 'verified': True}

def application(item, authority):
    result = {'publication': item['publication'], 'application': 'not-pinned'}
    if not isinstance(authority, Authority) or item['review'] != 'approve':
        return result
    pub, p = item['publication'], item['proposal']
    if pub.get('state') != 'merged' or not pub.get('verified'):
        return result
    try:
        authority = refresh(authority)
        from tugboat.proposal_review import check_authority
        check_authority(p, item['approval']['owner'], authority)
        approved(item, authority, authority.repo, merged=True)
        state = teamcopy.read_state(authority.repo)
        if not state or state['team_repo'] != source.context(authority.repo)['address'].url:
            return result
        pin = commit(authority.clone, state['revision'])
        ancestor = subprocess.run(['git', '-C', str(authority.clone), 'merge-base', '--is-ancestor', pub['revision'], pin], capture_output=True)
        if ancestor.returncode or blob(authority.clone, pin, p['destination'], optional=True) != p['content'].encode():
            return result
        copy_root = teamcopy.copy_path(authority.repo)
        copied = copy_root / p['destination']
        if copy_root.is_symlink() or not copied.resolve().is_relative_to(copy_root.resolve()):
            return result
        if not copied.is_file() or copied.is_symlink() or copied.read_bytes() != p['content'].encode():
            return result
        result['application'] = 'pinned'
        result['revision'] = pin
    except (DataError, OSError, KeyError):
        pass
    return result
