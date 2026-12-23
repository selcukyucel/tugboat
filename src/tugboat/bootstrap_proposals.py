"""Export one finding as a private draft with an explicit proposed text."""
from __future__ import annotations
import argparse
import hashlib
import os
from pathlib import Path
import tempfile
from tugboat import bootstrap, bootstrap_review, bootstrap_source, proposal_review
from tugboat.errors import DataError
from tugboat.strict_json import pretty_json, read_text_file

def export(repo: Path, ctx: dict, folder: Path, args: argparse.Namespace) -> None:
    key = bootstrap.identifier(args.id)
    attempt = bootstrap.load(folder / f'run-{key}.json')
    plan = bootstrap.read_plan(folder, attempt['plan'])
    bootstrap.verify(ctx, plan, completed=True)
    if (attempt['id'] != key or attempt['state'] != 'previewable'
            or bootstrap.cancelled(folder, attempt) or attempt['done'] != plan['total']
            or attempt['total'] != plan['total']
            or any(attempt[k] != plan[k] for k in ('actor', 'revision'))):
        raise DataError('Export requires a completed run for this account and team revision.')
    files = bootstrap.read_packets(folder, attempt)
    bootstrap_review.verify_sources(repo, plan, files)
    guide = bootstrap_source.guidance(ctx)
    if guide['problems']:
        raise DataError('Resolve team guidance errors before export.')
    history = bootstrap.load(folder / (key + '.history'))
    candidates = list(bootstrap_review.candidates(plan, attempt, files, history, guide))
    selected = next((note for note in candidates if note.key == args.finding), None)
    if not selected or selected.blocked:
        raise DataError('Select an unblocked finding from tug bootstrap review with --list.')
    content = read_text_file(args.content_file, max_bytes=19_000)
    if not content.strip() or bootstrap_source.sensitive(content):
        raise DataError('Use explicit shareable proposed text without sensitive source inputs.')
    file = next(item for item in files if item['path'] == selected.path)
    raw = bootstrap_source.read(repo, 'cat-file', 'blob', file['blob'])
    proposal = dict(key=selected.key, source=plan['app'], source_revision=plan['commit'],
        observation=selected.summary, content=content,
        evidence=[dict(kind='code', path=selected.path, revision=plan['commit'],
                       sha256=hashlib.sha256(raw).hexdigest())],
        coverage=[selected.path], exceptions=[selected.warning] if selected.warning else [],
        confidence_rationale='A scan finding supports review. It does not establish intended policy.',
        owner=args.owner, resource_kind=args.resource_kind, destination=args.destination,
        validation='unverified', adoption='proposed', enforcement='advisory', inheritance='default')
    proposal_review.validate(proposal)
    descriptor, name = tempfile.mkstemp(dir=folder, prefix='proposal-', suffix='.json')
    try:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(pretty_json(proposal))
        proposal_review.run(argparse.Namespace(action='import', file=Path(name), store=args.store))
    finally:
        Path(name).unlink(missing_ok=True)
