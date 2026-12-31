import subprocess, os, sys, re
from pathlib import Path
B='dc9c92cc56fb3255c0aee8c59cef60ae15d0147c'
H='b3b5a04bc4068620e85876ca8b7de702377ca266'
def git(*a):return subprocess.check_output(['git',*a],text=True)
git('checkout','--detach',H);assert git('rev-parse','HEAD').strip()==H
f=Path('rust/crates/mastercoin-private-sender/src/hardening.rs')
head=f.read_text()
start=head.index('    #[test]\n    fn regression_deepseek_reconcile_reorg_shield_nonce_retry')
end=head.index('    /// Regression (Gemini B-3):',start)
tests=head[start:end]
cmd=['cargo','test','--locked','--manifest-path','rust/Cargo.toml','-p','mastercoin-private-sender','--lib','regression_deepseek_reconcile','--','--nocapture']
def run():
 p=subprocess.run(cmd,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
 print(p.stdout,flush=True);return p
git('checkout','--force','--detach',B);assert git('rev-parse','HEAD').strip()==B
base=f.read_text()
marker='    /// Regression (Gemini B-3):'
assert base.count(marker)==1
f.write_text(base.replace(marker,tests+marker,1))
print('=== BASE with injected tests',B,flush=True)
b=run()
git('checkout','--force','--detach',H);assert git('rev-parse','HEAD').strip()==H
print('=== FIXED',H,flush=True)
h=run()
ok=(b.returncode!=0 and 'test result: FAILED. 1 passed; 1 failed' in b.stdout
 and 'stale canonical next nonce must be dropped after reorg reconcile' in b.stdout
 and h.returncode==0 and 'test result: ok. 2 passed; 0 failed' in h.stdout)
print('Base-fail/fixed-pass demonstrated:',ok)
sys.exit(0 if ok else 1)
