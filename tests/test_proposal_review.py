"""Offline acceptance checks use disposable Git snapshots and real SSH signatures."""
from copy import deepcopy
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from tugboat import proposal_review as review, proposal_context as trust
from tugboat.cli import main
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json, read_json_file

class ProposalReviewTests(unittest.TestCase):
    def command(self, *args, **kw):
        result = subprocess.run(args, capture_output=True, check=True, **kw)
        return result.stdout.decode().strip()

    def git(self, repo, *args):
        return self.command('git', '-C', str(repo), *args)

    def commit(self, repo, approve=False):
        self.git(repo, 'add', '.')
        self.git(repo, '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture snapshot')
        sha = self.git(repo, 'rev-parse', 'HEAD')
        if approve:
            self.git(repo, 'update-ref', 'refs/remotes/origin/main', sha)
        return sha

    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root, self.team, self.copy = [self.base / x for x in ('app', 'team', 'installed')]
        for repo in (self.root, self.team):
            repo.mkdir(); self.git(repo, 'init', '-q', '-b', 'main')
            self.git(repo, 'config', 'user.email', 'fixture@example.invalid')
            self.git(repo, 'config', 'user.name', 'Fixture Owner')
        self.keyfile = self.base / 'owner-key'
        self.command('ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(self.keyfile))
        (self.root / 'example.txt').write_text('shareable evidence')
        source_revision = self.commit(self.root)
        self.p = dict(key='logging', source='app', source_revision=source_revision,
            observation='Two modules agree; one contradicts this practice.', content='Prefer structured logs.',
            evidence=[dict(kind='code', path='example.txt', revision=source_revision, sha256=hashlib.sha256(b'shareable evidence').hexdigest())],
            coverage=['module-a', 'module-b'], exceptions=['module-c contradicts this practice'],
            confidence_rationale='Two examples agree; one disagrees.', owner='owner', resource_kind='instruction',
            destination='instructions/logging.md', validation='passed', adoption='proposed', enforcement='advisory', inheritance='default')
        self.policy = {'schema':1, 'apps':{'app':{'owners':{'owner':[self.p['destination']]}, 'mandatory':{}}}}
        (self.team / 'permissions').mkdir()
        self.write_policy()
        (self.team / 'signers').write_text('owner namespaces="git" ' + self.keyfile.with_suffix('.pub').read_text())
        self.team_revision = self.commit(self.team, approve=True)
        self.app_state = {'team_repo':'https://github.com/acme/team', 'revision':self.team_revision}
        def context(repo):
            if Path(repo).resolve() != self.root.resolve():
                raise DataError('Unregistered application.')
            return dict(team='github.com/acme/team', app='app', clone=self.team, revision=self.git(self.team,'rev-parse','refs/remotes/origin/main'), address=SimpleNamespace(url='https://github.com/acme/team'))
        for mocker in (patch('tugboat.bootstrap_source.context', side_effect=context),
                       patch('tugboat.teamcopy.read_state', side_effect=lambda repo: self.app_state),
                       patch('tugboat.teamcopy.copy_path', return_value=self.copy)):
            mocker.start();self.addCleanup(mocker.stop)
        self.authority = trust.load(self.root)
        self.state = review.empty();self.key = review.put(self.state,self.p)
        self.store = self.base / 'review.json'

    def write_policy(self):
        (self.team / trust.POLICY).write_text(canonical_json(self.policy))

    def signature(self, message, key=None):
        return self.command('ssh-keygen','-Y','sign','-f',str(key or self.keyfile),'-n',trust.NAMESPACE, input=canonical_json(message).encode()) + '\n'

    def decide(self, action='approve', **options):
        actor=options.pop('actor','owner'); authority=options.pop('authority',self.authority)
        token=options.pop('token',review.preview(self.state,self.key,authority)['token'])
        signature=options.pop('signature',None)
        if action == 'approve' and signature is None and isinstance(authority,trust.Authority):
            signature=self.signature(trust.request(self.state['findings'][self.key]['proposal'],actor,authority))
        review.decide(self.state,self.key,action,actor,options.pop('rationale','Reviewed the documented exception.'),authority,self.root,token,signature=signature,**options)

    def test_frequency_does_not_adopt(self):
        item=self.state['findings'][self.key]
        self.assertEqual(item['review'],'pending')
        self.assertEqual(item['publication']['state'],'draft')
        self.assertEqual(review.application_status(item,self.authority)['application'],'not-pinned')

    def test_authorised_owner_signature_and_replay(self):
        self.decide(); count=len(self.state['history']);self.decide()
        self.assertEqual(len(self.state['history']),count)
        self.assertEqual(review.current_review(self.state['findings'][self.key],self.authority,self.root),'approve')

    def test_unsigned_or_wrong_owner_cannot_approve(self):
        p=self.state['findings'][self.key]['proposal']
        with self.assertRaises(DataError):
            review.decide(self.state,self.key,'approve','owner','Reviewed',self.authority,self.root,review.preview(self.state,self.key,self.authority)['token'])
        with self.assertRaises(DataError):self.decide(actor='other')
        other=self.base/'other-key';self.command('ssh-keygen','-q','-t','ed25519','-N','','-f',str(other))
        bad=self.signature(trust.request(p,'owner',self.authority),other)
        with self.assertRaises(DataError):self.decide(signature=bad)

    def test_unverified_or_failed_guidance_cannot_approve(self):
        for value in ('unverified','failed'):
            self.state['findings'][self.key]['proposal']['validation']=value
            with self.assertRaises(DataError):self.decide()

    def test_caller_authority_cannot_replace_approved_team_policy(self):
        with self.assertRaises(DataError):self.decide(authority={'owners':{'owner':[self.p['destination']]},'mandatory':{}})
        self.authority['owners']['owner'].append('extra.md')
        with self.assertRaises(DataError):self.decide()

    def test_unmerged_policy_edit_does_not_grant_authority(self):
        self.policy['apps']['app']['owners']['attacker']=[self.p['destination']]
        self.write_policy()
        self.assertNotIn('attacker',trust.load(self.root)['owners'])

    def test_missing_app_delegation_blocks_review(self):
        self.policy['apps']={};self.write_policy();self.commit(self.team,approve=True)
        with self.assertRaises(DataError):trust.load(self.root)

    def test_mandatory_parent_conflict_is_not_overridable(self):
        self.policy['apps']['app']['mandatory'][self.p['destination']]=review.digest('Parent requirement.')
        self.write_policy();self.commit(self.team,approve=True);self.authority=trust.load(self.root)
        with self.assertRaisesRegex(DataError,'mandatory parent'):self.decide()

    def test_matching_mandatory_parent_allows_signed_decision(self):
        self.p.update(inheritance='mandatory', enforcement='required')
        review.put(self.state,self.p)
        self.policy['apps']['app']['mandatory'][self.p['destination']]=review.digest(self.p['content'])
        self.write_policy();self.commit(self.team,approve=True);self.authority=trust.load(self.root);self.decide()

    def test_security_resources_keep_separate_approval_paths(self):
        for kind in ('permission','signer','authority'):
            self.state['findings'][self.key]['proposal']['resource_kind']=kind
            with self.assertRaisesRegex(DataError,'separate approval'):self.decide()

    def test_changed_proposal_fields_invalidate_owner_signature(self):
        signature=self.signature(trust.request(self.p,'owner',self.authority))
        for field,value in [('content','Changed text'),('destination','other/file.md'),('source_revision','a'*40),('evidence',[])]:
            self.state=review.empty();self.key=review.put(self.state,self.p);self.decide()
            changed=deepcopy(self.p);changed[field]=value
            self.assertEqual(review.put(self.state,changed),self.key)
            self.assertEqual(self.state['findings'][self.key]['review'],'pending')
            with self.assertRaises(DataError):self.decide(signature=signature)

    def test_fabricated_revision_labels_are_rejected(self):
        for field in ('source','evidence'):
            p=deepcopy(self.p)
            if field=='source':p['source_revision']='a'*40
            else:p['evidence'][0]['revision']='a'*40
            review.put(self.state,p)
            with self.assertRaises(DataError):self.decide()

    def test_new_source_commit_or_changed_evidence_is_stale(self):
        self.decide();(self.root/'example.txt').write_text('changed')
        self.assertEqual(review.current_review(self.state['findings'][self.key],self.authority,self.root),'stale')
        self.commit(self.root)
        with self.assertRaises(DataError):self.decide()

    def test_destination_content_changed_after_approval_is_stale(self):
        self.decide();target=self.team/self.p['destination'];target.parent.mkdir();target.write_text('Conflicting content')
        self.assertEqual(review.current_review(self.state['findings'][self.key],self.authority,self.root),'stale')
        self.commit(self.team,approve=True)
        self.assertEqual(review.current_review(self.state['findings'][self.key],trust.load(self.root),self.root),'stale')

    def test_revoked_owner_or_changed_signers_invalidates_approval(self):
        self.decide();self.policy['apps']['app']['owners']={};self.write_policy();self.commit(self.team,approve=True)
        self.assertEqual(review.current_review(self.state['findings'][self.key],self.authority,self.root),'stale')

    def test_evidence_references_do_not_store_private_inputs(self):
        for kind in ('code','test','document','interview'):
            p=deepcopy(self.p);p['evidence'][0]['kind']=kind;review.validate(p)
            p['evidence'][0]['raw']='private transcript'
            with self.assertRaises(DataError):review.validate(p)

    def test_partial_review_resume_and_private_history(self):
        other=deepcopy(self.p);other['key']='second';other_key=review.put(self.state,other)
        self.decide('defer');review.save(self.store,self.state);loaded=read_json_file(self.store)
        self.assertEqual(loaded['findings'][other_key]['review'],'pending')
        self.assertEqual(loaded['findings'][self.key]['review'],'defer')
        self.assertEqual(self.store.stat().st_mode & 0o777,0o600)

    def test_pending_rejected_deferred_selected_never_adopt(self):
        for action in ('reject','defer','select'):
            self.decide(action);item=self.state['findings'][self.key]
            item['publication']={'state':'merged','revision':self.team_revision,'verified':True}
            self.assertEqual(review.application_status(item,self.authority)['application'],'not-pinned')

    def test_superseded_replay_does_not_resurrect_approval(self):
        self.decide();self.decide('reject');n=len(self.state['history'])
        with self.assertRaisesRegex(DataError,'superseded'):self.decide()
        self.assertEqual(len(self.state['history']),n)

    def test_changed_preview_cannot_apply(self):
        token=review.preview(self.state,self.key,self.authority)['token']
        self.state['findings'][self.key]['proposal']['content']='changed'
        with self.assertRaisesRegex(DataError,'preview changed'):self.decide('select',token=token)

    def test_cli_rechecks_destination_and_store_after_confirmation(self):
        signature=self.base/'request.sig';signature.write_text(self.signature(trust.request(self.p,'owner',self.authority)))
        args=['proposal','--store',str(self.store),'--app',str(self.root),'review',self.key,'--decision','approve','--actor','owner','--rationale','Reviewed exceptions.','--signature',str(signature)]
        for mutation in ('destination','store','authority'):
            review.save(self.store,self.state)
            def mutate(prompt):
                if mutation=='destination':
                    target=self.team/self.p['destination'];target.parent.mkdir(exist_ok=True);target.write_text('changed')
                elif mutation=='store':
                    changed=deepcopy(self.state);changed['findings'][self.key]['proposal']['content']='changed';review.save(self.store,changed)
                else:
                    self.policy['apps']['app']['owners']={};self.write_policy();self.commit(self.team,approve=True)
                return self.key
            with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()),patch('builtins.input',side_effect=mutate):
                self.assertEqual(main(args),1)
            self.assertEqual(read_json_file(self.store)['findings'][self.key]['review'],'pending')
            (self.team/self.p['destination']).unlink(missing_ok=True)

    def test_cli_decline_and_round_trip(self):
        review.save(self.store,self.state)
        signature=self.base/'proof.sig';signature.write_text(self.signature(trust.request(self.p,'owner',self.authority)))
        args=['proposal','--store',str(self.store),'--app',str(self.root),'review',self.key,'--decision','approve','--actor','owner','--rationale','Reviewed exceptions.','--signature',str(signature)]
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()),patch('builtins.input',return_value='wrong'):
            self.assertEqual(main(args),1)
        with contextlib.redirect_stdout(io.StringIO()),patch('builtins.input',return_value=self.key):
            self.assertEqual(main(args),0)
        self.assertEqual(read_json_file(self.store)['findings'][self.key]['review'],'approve')
        output=io.StringIO()
        with contextlib.redirect_stdout(output):self.assertEqual(main(['proposal','--store',str(self.store),'show',self.key]),0)
        self.assertEqual(json.loads(output.getvalue()),self.p)

    def published_fixture(self):
        self.decide();baseline=self.team_revision
        target=self.team/self.p['destination'];target.parent.mkdir();target.write_text(self.p['content'])
        head=self.commit(self.team);self.git(self.team,'reset','--hard',baseline)
        self.pr={'state':'OPEN','headRefOid':head,'mergeCommit':None,'baseRefName':'main','url':'https://github.com/acme/team/pull/12'}
        original=subprocess.run
        def run(args,**kw):
            if args[0]=='gh':
                self.assertIn('GH_CONFIG_DIR',kw['env']);self.assertEqual(kw['env']['GH_TOKEN'],'fixture-token')
                return SimpleNamespace(returncode=0,stdout=canonical_json(self.pr))
            return original(args,**kw)
        for mocker in (patch('subprocess.run',side_effect=run),patch.dict(os.environ,{'GH_TOKEN':'fixture-token'})):
            mocker.start();self.addCleanup(mocker.stop)
        return head

    def publish(self,stage,revision):
        review.publish_record(self.state,self.key,stage,revision,'https://github.com/acme/team/pull/12','owner',self.authority,self.root,review.preview(self.state,self.key,self.authority)['token'])

    def test_verified_merge_is_separate_from_actual_application_pin(self):
        head=self.published_fixture();self.publish('submitted',head);self.publish('submitted',head)
        self.git(self.team,'reset','--hard',head);self.git(self.team,'update-ref','refs/remotes/origin/main',head)
        self.pr.update(state='MERGED',mergeCommit={'oid':head});self.authority=trust.load(self.root)
        self.publish('merged',head);self.publish('merged',head)
        item=self.state['findings'][self.key]
        self.assertEqual(review.application_status(item,self.authority)['application'],'not-pinned')
        self.app_state['revision']=head;target=self.copy/self.p['destination'];target.parent.mkdir(parents=True);target.write_text(self.p['content'])
        self.assertEqual(review.application_status(item,self.authority)['application'],'pinned')
        target.write_text('tampered installation')
        self.assertEqual(review.application_status(item,self.authority)['application'],'not-pinned')
        self.assertEqual([e['event'] for e in self.state['history']],['observed','approve','submitted','merged'])

    def test_fabricated_review_commit_and_wrong_base_are_rejected(self):
        head=self.published_fixture()
        for field,value in [('headRefOid','a'*40),('baseRefName','other'),('state','CLOSED'),('url','https://github.com/other/repo/pull/12')]:
            old=self.pr[field];self.pr[field]=value
            with self.assertRaises(DataError):self.publish('submitted',head)
            self.pr[field]=old
        with self.assertRaises(DataError):self.publish('submitted','not-a-real-commit')
        with self.assertRaises(DataError):self.publish('merged',head)

    def test_publication_requires_environment_token_without_keychain(self):
        with patch.dict(os.environ,{},clear=True),patch('subprocess.run',side_effect=AssertionError('No tool should run without token')):
            with self.assertRaises(DataError):trust.publication(self.authority,self.p,'submitted',self.team_revision,'https://github.com/acme/team/pull/12')

    def test_arbitrary_pin_argument_cannot_claim_adoption(self):
        item=self.state['findings'][self.key];item['publication']={'state':'merged','revision':'fabricated','verified':True}
        self.assertEqual(review.application_status(item,'fabricated')['application'],'not-pinned')

    def test_source_and_destination_symlink_escape(self):
        (self.root/'example.txt').unlink();(self.root/'example.txt').symlink_to(self.base/'private.txt')
        with self.assertRaises(DataError):self.decide()

    def test_storage_remains_private_and_outside_checkout(self):
        with self.assertRaises(DataError):review.private_store(Path.cwd()/'.tugboat/proposals.json')
        shared=self.base/'shared';shared.mkdir(mode=0o755)
        with self.assertRaises(DataError):review.private_store(shared/'review.json')

    def test_security_destination_cannot_hide_under_instruction_kind(self):
        p=deepcopy(self.p);p['destination']='permissions/proposal-review.json'
        self.policy['apps']['app']['owners']['owner'].append(p['destination'])
        self.write_policy();self.commit(self.team,approve=True);self.authority=trust.load(self.root)
        review.put(self.state,p)
        with self.assertRaisesRegex(DataError,'separate approval'):self.decide()

    def test_owner_signature_is_bound_to_exact_authority_and_destination(self):
        proof=self.signature(trust.request(self.p,'owner',self.authority))
        self.policy['apps']['app']['mandatory'][self.p['destination']]=review.digest(self.p['content'])
        self.write_policy();self.commit(self.team,approve=True);self.authority=trust.load(self.root)
        with self.assertRaises(DataError):self.decide(signature=proof)

    def test_forged_approval_cannot_claim_actual_pin(self):
        head=self.published_fixture();self.publish('submitted',head)
        self.git(self.team,'reset','--hard',head);self.git(self.team,'update-ref','refs/remotes/origin/main',head)
        self.pr.update(state='MERGED',mergeCommit={'oid':head});self.authority=trust.load(self.root);self.publish('merged',head)
        self.app_state['revision']=head;target=self.copy/self.p['destination'];target.parent.mkdir(parents=True);target.write_text(self.p['content'])
        item=self.state['findings'][self.key];item['approval']['signature']='forged'
        self.assertEqual(review.application_status(item,self.authority)['application'],'not-pinned')

    def test_local_rejection_and_deferral_need_no_policy_authority(self):
        review.save(self.store,self.state)
        for action in ('select','reject','defer'):
            args=['proposal','--store',str(self.store),'--app',str(self.root),'review',self.key,'--decision',action,'--actor','local-reviewer','--rationale','Keep this as a local review decision.']
            with patch('tugboat.proposal_context.load',side_effect=DataError('No Team policy.')),contextlib.redirect_stdout(io.StringIO()),patch('builtins.input',return_value=self.key):
                self.assertEqual(main(args),0)
            item=read_json_file(self.store)['findings'][self.key]
            self.assertEqual(item['review'],action);self.assertIsNone(item['approval'])

    def test_signed_request_cli_creates_exact_public_message(self):
        review.save(self.store,self.state);output=self.base/'request.json'
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['proposal','--store',str(self.store),'--app',str(self.root),'request',self.key,'--output',str(output)]),0)
        self.assertEqual(output.read_text(),canonical_json(trust.request(self.p,'owner',self.authority)))
        self.assertEqual(read_json_file(self.store)['findings'][self.key]['review'],'pending')

    def test_matching_text_cannot_weaken_or_retire_mandatory_parent(self):
        self.policy['apps']['app']['mandatory'][self.p['destination']]=review.digest(self.p['content'])
        self.write_policy();self.commit(self.team,approve=True);self.authority=trust.load(self.root)
        for changes in ({'inheritance':'default','enforcement':'required'},{'inheritance':'mandatory','enforcement':'advisory'},{'inheritance':'mandatory','enforcement':'required','adoption':'retire'}):
            p=deepcopy(self.p);p.update(changes);review.put(self.state,p)
            with self.assertRaisesRegex(DataError,'mandatory parent'):self.decide()

    def test_mandatory_inheritance_keeps_advisory_enforcement_separate(self):
        self.p.update(inheritance='mandatory',enforcement='advisory')
        review.put(self.state,self.p)
        self.policy['apps']['app']['mandatory'][self.p['destination']]={'content':review.digest(self.p['content']),'enforcement':'advisory'}
        self.write_policy();self.commit(self.team,approve=True);self.authority=trust.load(self.root);self.decide()

    def test_legacy_unsigned_approval_requires_new_owner_signature(self):
        item=self.state['findings'][self.key]
        item.update(review='approve',approval={'owner':'owner','proposal':review.digest(self.p),'authority':review.digest(self.authority)})
        self.assertEqual(review.current_review(item,self.authority,self.root),'stale')
        with self.assertRaisesRegex(DataError,'new owner signature'):
            trust.approved(item,self.authority,self.root)

    def test_malformed_github_response_is_a_data_error(self):
        head=self.published_fixture();self.pr['mergeCommit']=[];self.pr['state']='MERGED'
        with self.assertRaises(DataError):self.publish('merged',head)
