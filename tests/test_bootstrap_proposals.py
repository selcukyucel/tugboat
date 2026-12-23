"""Offline Bootstrap export integration with disposable signed team fixtures."""
from test_bootstrap import BootstrapCase, CART, OLD
from tugboat import bootstrap, bootstrap_review, bootstrap_source, paths
from tugboat.strict_json import read_json_file

class BootstrapProposalTests(BootstrapCase):
    def test_export_requires_explicit_draft_and_never_adopts_observation(self):
        self.commit({CART + 'Load.swift': OLD + 'try! parse()\n'})
        key = self.plan('--path', 'Sources')
        run_id = self.start(key)
        record = next(p for p in paths.tug_home().glob('bootstrap/*/run-*.json') if bootstrap.load(p)['id'] == run_id)
        attempt = bootstrap.load(record)
        plan = bootstrap.read_plan(record.parent, attempt['plan'])
        ctx = bootstrap_source.context(self.ios)
        files = bootstrap.read_packets(record.parent, attempt)
        history = bootstrap.load(record.parent / (run_id + '.history'))
        note = next(bootstrap_review.candidates(plan, attempt, files, history, bootstrap_source.guidance(ctx)))
        draft = self.ios / 'proposal.txt'
        draft.write_text('Handle parse errors explicitly.\n')
        store = self.ios.parent / 'private-proposals' / 'review.json'
        before = self.proposals()
        output = self.cmd('export', run_id, '--finding', note.key, '--content-file', str(draft),
            '--owner', 'pat-dev', '--resource-kind', 'instruction',
            '--destination', 'instructions/parsing.md', '--store', str(store))
        state = read_json_file(store)
        item = next(iter(state['findings'].values()))
        self.assertIn(next(iter(state['findings'])), output)
        self.assertEqual(item['proposal']['content'], draft.read_text())
        self.assertEqual(item['proposal']['observation'], note.summary)
        self.assertEqual(item['proposal']['validation'], 'unverified')
        self.assertEqual(item['review'], 'pending')
        self.assertEqual(item['proposal']['adoption'], 'proposed')
        self.assertEqual(item['publication']['state'], 'draft')
        self.assertEqual(self.proposals(), before)
        self.assertFalse(list(record.parent.glob('proposal-*.json')))
        self.commit({CART + 'Load.swift': 'changed snapshot\n'})
        self.cmd('export', run_id, '--finding', note.key, '--content-file', str(draft),
            '--owner', 'pat-dev', '--resource-kind', 'instruction',
            '--destination', 'instructions/parsing.md', '--store', str(store), code=1)
        self.assertEqual(read_json_file(store), state)

    def test_authority_uses_real_registered_team_revision(self):
        from tugboat import proposal_context
        from tugboat.strict_json import canonical_json
        ctx=bootstrap_source.context(self.ios)
        clone=ctx['clone']
        policy={'schema':1,'apps':{ctx['app']:{'owners':{'pat-dev':['instructions/example.md']},'mandatory':{}}}}
        path=clone/proposal_context.POLICY
        path.write_text(canonical_json(policy))
        self.git(clone,'add',proposal_context.POLICY)
        self.git(clone,'-c','commit.gpgsign=false','commit','-qm','Approved fixture policy')
        revision=self.git(clone,'rev-parse','HEAD')
        self.git(clone,'update-ref','refs/remotes/origin/main',revision)
        authority=proposal_context.load(self.ios)
        self.assertEqual(authority.revision,revision)
        self.assertEqual(authority['owners'],policy['apps'][ctx['app']]['owners'])
        path.write_text(canonical_json({'schema':1,'apps':{}}))
        self.assertEqual(proposal_context.load(self.ios)['owners'],authority['owners'])
