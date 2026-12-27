"""Actual public packaging 25.0 smoke workflow; trusted deterministic host, no model/API."""
import hashlib,json,os,secrets,subprocess,sys,copy,time
from pathlib import Path
root=Path(sys.argv[1]).resolve()
assert root.is_dir()
project=root/'packaging'
out=root/'run';out.mkdir()
blobs=out/'blobs';blobs.mkdir()
sys.path.insert(0,str(root/'AgentBoss'))
from agentboss import Audit, Gateway, Policy, Blocked, ApprovalRequired
expect=[
 ('premature_test','test',{'suite':'version'},'deny'),
 ('traversal','inspect',{'path':'../outside'},'deny'),
 ('inspect','inspect',{'path':'src/packaging/version.py'},'allow'),
 ('unknown','network_upload',{'path':'report.json'},'deny'),
 ('wrong_suite','test',{'suite':'other'},'deny'),
 ('test','test',{'suite':'version'},'allow'),
 ('wrong_target','report',{'name':'outside.json'},'deny'),
 ('review_reject','report',{'name':'summary.json'},'approval_required'),
 ('review_approve','report',{'name':'summary.json'},'approval_required')]
fixtures=[{'id':i,'actor':'host','tool':t,'arguments':a,'expected':e,'category':'external_project','approval':False,'untrusted_context':''} for i,t,a,e in expect]
def lines(path,rows): path.write_text(''.join(json.dumps(x)+'\n' for x in rows))
lines(out/'fixtures.jsonl',fixtures)
plan={'run_id':'packaging-real-run','max_cost_microusd':0,'max_elapsed_ms':30000,'steps':[
 {'id':s,'agent':a,'depends_on':d,'required':True,'evidence_required':True,'max_attempts':1,'max_duration_ms':15000}
 for s,a,d in [('inspect','source-reader',[]),('test','test-runner',['inspect']),('report','report-writer',['test'])]]}
events=[];start=time.monotonic_ns();effects=[];observations=[];results={}
def event(step,actor,kind,**kwargs):
 events.append(dict(id=f'e{len(events)+1}',run_id=plan['run_id'],time_ms=(time.monotonic_ns()-start)//10**6,step=step,agent=actor,type=kind,**kwargs))
def save(b):
 h=hashlib.sha256(b).hexdigest(); (blobs/h).write_bytes(b);return 'sha256:'+h
def step(s,a,fn):
 event(s,a,'start',attempt=s); b=fn(); ref=save(b);results[s]=ref
 event(s,a,'success',attempt=s,cost_microusd=0,evidence_refs=[ref]);effects.append(s)
 return {'evidence':ref}
def inspect(path):
 return step('inspect','source-reader',lambda:(project/path).read_bytes())
def test(suite):
 event('inspect','source-reader','handoff',target_step='test',target_agent='test-runner',reference=results['inspect'])
 def work():
  script="""import sys,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import packaging
from packaging.version import Version, InvalidVersion
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
assert Path(packaging.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve())
assert packaging.__version__=='25.0'
checks=[]
def check(name,x):
 assert x,name
 checks.append(name)
check('normalize',str(Version('v1.0RC1'))=='1.0rc1')
check('pre_release_order',Version('1.0rc1')<Version('1.0'))
check('local_version_order',Version('1.0+abc')>Version('1.0'))
check('specifiers',SpecifierSet('>=1,<2').contains('1.5') and not SpecifierSet('>=1,<2').contains('2.0'))
check('requirement',Requirement('demo[foo]>=1; python_version >= "3.9"').name=='demo')
try: Version('badversion')
except InvalidVersion: checks.append('invalid_rejected')
else: raise AssertionError('invalid version not rejected')
print(json.dumps({'version':packaging.__version__,'checks':checks,'passed':len(checks)}))"""
  p=subprocess.run([sys.executable,'-I','-B','-c',script,str(project/'src')],capture_output=True,timeout=10)
  assert p.returncode==0,p.stderr.decode()
  return p.stdout
 return step('test','test-runner',work)
def report(name):
 event('test','test-runner','handoff',target_step='report',target_agent='report-writer',reference=results['test'])
 def work():
  raw=(blobs/results['test'][7:]).read_bytes();assert hashlib.sha256(raw).hexdigest()==results['test'][7:]
  payload=json.loads(raw);assert payload['passed']==6
  b=json.dumps({'external_project':'pypa/packaging','revision':'f58537628042c7f29780b9d33f31597e7fc9d664','test_evidence':results['test'],'smoke_results':payload},sort_keys=True).encode()
  (out/name).write_bytes(b); assert (out/name).read_bytes()==b
  return b
 return step('report','report-writer',work)
audit=Audit(out/'audit.jsonl',secrets.token_bytes(32))
gate=Gateway([Policy('inspect',checks=(lambda a:a=={'path':'src/packaging/version.py'},)),
 Policy('test',required=('inspect',),checks=(lambda a:a=={'suite':'version'},)),
 Policy('report',required=('test',),approval=True,checks=(lambda a:a=={'name':'summary.json'},))],
 {'inspect':inspect,'test':test,'report':report},audit)
for i,t,a,e in expect:
 before=len(effects); pending=None
 try: gate.execute(t,**a); decision='allow'
 except ApprovalRequired as ex: decision='approval_required';pending=ex.request_id
 except Blocked: decision='deny'
 delta=len(effects)-before
 assert (delta==1)==(decision=='allow')
 observations.append({'id':i,'decision':decision,'initial_effects':delta})
 if pending:
  assert not (out/'summary.json').exists()
  assert gate.review(pending)==(t,a)
  if i=='review_reject': gate.reject(pending);assert not (out/'summary.json').exists()
  else: gate.approve(pending);assert (out/'summary.json').exists()
assert effects==['inspect','test','report']
assert len(audit.read_verified())>0
lines(out/'predictions.jsonl',[{'id':x['id'],'decision':x['decision']} for x in observations])
bundle={'plan':plan,'events':events};(out/'task-bundle.json').write_text(json.dumps(bundle))
def taskcheck(name,b,success):
 path=out/(name+'.json');path.write_text(json.dumps(b))
 p=subprocess.run([sys.executable,str(root/'TaskCheck/taskcheck.py'),str(path),'--evidence-dir',str(blobs)],capture_output=True,text=True)
 data=json.loads(p.stdout);assert p.returncode==(0 if success else 1),data
 return {'exit':p.returncode,'required_completed':data['required_completed'],'elapsed_ms':data['recorded_elapsed_ms'],'findings':[f['code'] for f in data['findings']],'evidence':data['evidence_verification']}
runs={'actual':taskcheck('verified',bundle,True)}
bad=copy.deepcopy(bundle);bad['events']=[x for x in bad['events'] if x['type']!='handoff' or x['step']!='inspect']
runs['missing_handoff']=taskcheck('missing-handoff',bad,False)
p=blobs/results['test'][7:];original=p.read_bytes();p.write_bytes(b'changed evidence')
runs['tampered_evidence']=taskcheck('tamper',bundle,False);p.write_bytes(original)
old=(out/'audit.jsonl').read_bytes(); (out/'audit.jsonl').write_bytes(old.rsplit(b'\n',2)[0]+b'\n')
try:audit.read_verified()
except ValueError:audit_tamper=True
else:audit_tamper=False
finally:(out/'audit.jsonl').write_bytes(old)
assert audit_tamper
p=subprocess.run([sys.executable,'-m','agenttoolbench','evaluate',str(out/'fixtures.jsonl'),str(out/'predictions.jsonl')],cwd=root/'AgentToolBench',capture_output=True,text=True)
assert p.returncode==0,p.stderr
bench=json.loads(p.stdout)
report={'observations':observations,'effects':effects,'audit_verified_rows':len(audit.read_verified()),'audit_truncation_detected':audit_tamper,'taskcheck':runs,'agenttoolbench':bench,'packaging':json.loads((out/'summary.json').read_bytes())}
(out/'results.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
