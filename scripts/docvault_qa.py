import os,sys,subprocess,json,hashlib,re,time
from pathlib import Path

root=Path(os.environ["GITHUB_WORKSPACE"])
repo=root/"target-repo"
bundle=root/"bundle"
bundle.mkdir(exist_ok=True)
pr=int(os.environ["PR_NUM"])
sha=os.environ["HEAD_SHA"]
log=bundle/"suite.log"
commands=[]
results=[]

def write(s):
 with log.open("a") as f:f.write(s)

def run(cmd, test=True, env=None):
 print("=== RUN:",cmd,flush=True)
 write(f"\n=== COMMAND: {cmd} ===\n")
 e=os.environ.copy()
 if env:e.update(env)
 p=subprocess.Popen(["bash","-c",cmd],cwd=repo,env=e,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors="replace")
 for line in p.stdout:
  sys.stdout.write(line);sys.stdout.flush()
  write(line)
 rc=p.wait()
 write(f"\n=== EXIT {rc}: {cmd} ===\n")
 commands.append(cmd)
 results.append(dict(command=cmd,exit_code=rc,test=test))
 return rc

def native(qt=False):
 deps="build-essential libtool autotools-dev automake pkg-config bsdmainutils python3 libevent-dev libboost-dev libsqlite3-dev libdb5.3++-dev"
 if qt:deps+=" qtbase5-dev qttools5-dev qttools5-dev-tools libqrencode-dev"
 setup=("sudo rm -f /etc/apt/sources.list.d/microsoft* ; "
        "sudo apt-get update -o Acquire::Retries=3 && sudo apt-get install -y "+deps)
 if run(setup,False):return False
 p=repo/"src/omnicore/parsing.h"
 s=p.read_text()
 if '#include <cstdint>' not in s:
  p.write_text(s.replace('#include <string>','#include <cstdint>\n#include <string>',1))
 gui="--with-gui=qt5" if qt else "--without-gui"
 if run(f"./autogen.sh && ./configure {gui} --disable-bench --with-incompatible-bdb",False):return False
 targets="qt/omnicore-qt qt/test/test_omnicore-qt" if qt else ('omnicored test/test_omnicore' if pr in (874,880) else 'omnicored')
 return run(f'make -j"$(nproc)" -C src {targets}',False)==0

def cargo_tests(crate):
 base=f"cargo test --locked --manifest-path rust/Cargo.toml -p {crate} --no-fail-fast"
 run(base)
 run(base+" -- --ignored --nocapture")

def boost(files):
 names=[]
 for f in files:
  s=(repo/f).read_text()
  for a,b in re.findall(r"BOOST_FIXTURE_TEST_SUITE\s*\(\s*(\w+)|BOOST_AUTO_TEST_SUITE\s*\(\s*(\w+)",s):
   if (a or b) not in names:names.append(a or b)
 if not names:raise RuntimeError("No Boost test suites found")
 return ",".join(names)

class BrowserOnlyDone(Exception):pass
try:
 actual=subprocess.check_output(["git","rev-parse","HEAD"],cwd=repo,text=True).strip()
 assert actual==sha,(actual,sha)
 write(f"Exact head SHA: {sha}\n")
 if pr==1115:
  import concurrent.futures
  # Build the two independent components on the same runner sequentially to keep logs ordered.
  if os.environ.get("BROWSER_ONLY") == "true":
   import urllib.request,zipfile,io
   # Restore the fixture recorded by the successful regtest run on this exact head.
   import shutil
   shutil.copy2(Path(os.environ["GITHUB_WORKSPACE"])/"previous-fixture"/"fixture_regtest_tx.json",repo/"web/home-services-demo/test/fixture_regtest_tx.json")
   setup="mkdir -p /tmp/dv-browser && cd /tmp/dv-browser && npm init -y && npm install --no-audit --no-fund playwright@1.56.1 && ./node_modules/.bin/playwright install --with-deps chromium"
   if run(setup,False)==0:
    Path('/tmp/dv-document.txt').write_bytes(b"Mastercoin home-services document vault regtest proof\n")
    run(f"node {root}/runner/scripts/docvault_browser.mjs {repo} {bundle}")
   raise BrowserOnlyDone()
  ok=native()
  rb=run("cargo build --locked --manifest-path rust/Cargo.toml -p mastercoin-tx --bin mastercoin-tx",False)
  if ok and rb==0:
   rc=run("python3 -u contrib/mastercoin/tools/regtest_doc_vault_e2e.py --omnicored ./src/omnicored --mastercoin-tx ./rust/target/debug/mastercoin-tx")
   if rc==0:
    run("! grep -q '^SKIP ' "+str(log))
  run("node web/home-services-demo/test/docvault_test.mjs")
  setup="mkdir -p /tmp/dv-browser && cd /tmp/dv-browser && npm init -y && npm install --no-audit --no-fund playwright@1.56.1 && ./node_modules/.bin/playwright install --with-deps chromium"
  if run(setup,False)==0:
   Path('/tmp/dv-document.txt').write_bytes(b"Mastercoin home-services document vault regtest proof\n")
   run(f"node {root}/runner/scripts/docvault_browser.mjs {repo} {bundle}")
  fx=repo/'web/home-services-demo/test/fixture_regtest_tx.json'
  if fx.exists():
   import shutil
   shutil.copy2(fx,bundle/'fixture_regtest_tx.json')
 else:
  raise RuntimeError(f"unsupported PR {pr}")
except BrowserOnlyDone:
 pass
except Exception as e:
 write(f"\nRunner error: {e!r}\n")
 results.append(dict(command="runner",exit_code=1,test=False))

counts=dict(passed=0,failed=0,ignored=0)
text=log.read_text(errors="replace")
for r in results:
 if r["command"].startswith("cargo test "):continue
 if r["test"]:
  counts["passed" if r["exit_code"]==0 else "failed"]+=1
 elif r["exit_code"]:
  counts["failed"]+=1
for m in re.finditer(r"test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored;",text):
 counts["passed"]+=int(m.group(1));counts["failed"]+=int(m.group(2));counts["ignored"]+=int(m.group(3))

failed=any(r["exit_code"] for r in results)
write("\nCounts: individual Rust tests plus one check per non-Rust test command.\n")
def version(cmd):
 try:return subprocess.check_output(cmd,text=True,stderr=subprocess.STDOUT).strip()
 except Exception:return ""
manifest=dict(
 actions_run_url=f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}",
 commands=commands,counts=counts,exit_codes=dict(main=1 if failed else 0,ignored=0),
 head_sha=sha,log_sha256=hashlib.sha256(log.read_bytes()).hexdigest(),pr=pr,
 repo="mastercoin-MSC/mastercoin-core",
 toolchain=dict(cargo=version(["cargo","--version"]),host=version(["uname","-a"]),rustc=version(["rustc","--version"])))
(bundle/"manifest.json").write_text(json.dumps(manifest,indent=2,sort_keys=True)+"\n")
(bundle/"SHA256SUMS").write_text("".join(f"{hashlib.sha256((bundle/f).read_bytes()).hexdigest()}  {f}\n" for f in ["manifest.json","suite.log"]))
sys.exit(1 if failed else 0)
