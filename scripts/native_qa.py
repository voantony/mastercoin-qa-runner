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
 targets="qt/omnicore-qt qt/test/test_omnicore-qt" if qt else ('omnicored omnicore-cli test/test_omnicore' if pr==1061 else 'omnicored test/test_omnicore' if pr in (874,880) else 'omnicored')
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

try:
 actual=subprocess.check_output(["git","rev-parse","HEAD"],cwd=repo,text=True).strip()
 assert actual==sha,(actual,sha)
 write(f"Exact head SHA: {sha}\n")
 if pr==1061:
  if sha!="6468265cefe650a908e034dd04cd02421c6d1891":raise RuntimeError("unexpected head for #1061")
  run("cargo test --locked --manifest-path rust/Cargo.toml -p mastercoin-wire -p mastercoin-indexer --no-fail-fast")
  if native():
   run("git status --porcelain --untracked-files=no",False)
   run("sha256sum ./src/omnicored ./src/omnicore-cli ./src/test/test_omnicore",False)
   before=len(log.read_text(errors="replace"))
   rc=run("./src/test/test_omnicore --run_test=omnicore_freeze_unfreeze_receiver_tests --log_level=test_suite --report_level=short")
   unit=log.read_text(errors="replace")[before:].split("\n",1)[-1]
   if rc==0 and ("Entering test suite" not in unit or "Leaving test suite" not in unit or "freeze_unfreeze_receiver_tests.cpp" not in unit or "has passed with" not in unit or not re.search(r"[1-9][0-9]* test cases out of [0-9]+ passed",unit)):
    write("\nNative unit suite did not report successful completion.\n")
    results.append(dict(command="verify native unit suite",exit_code=1,test=False))
   before=len(log.read_text(errors="replace"))
   rc=run('python3 test/functional/omni_freeze_class_b.py --tmpdir=/tmp/omni-freeze-class-b-1061')
   fun=log.read_text(errors="replace")[before:]
   if rc==0 and ("Tests successful" not in fun or re.search(r"Test Skipped",fun,re.I)):
    write("\nFunctional test did not report successful completion.\n")
    results.append(dict(command="verify functional test",exit_code=1,test=False))
   if subprocess.check_output(["git","rev-parse","HEAD"],cwd=repo,text=True).strip()!=sha or subprocess.check_output(["git","status","--porcelain","--untracked-files=no"],cwd=repo,text=True).strip():
    results.append(dict(command="verify unchanged exact head",exit_code=1,test=False))
 elif pr==1029:
  cargo_tests("mastercoin-indexer")
  if native():
   if run("cargo build --locked --manifest-path rust/Cargo.toml -p mastercoin-indexer -p mastercoin-escrow --bins",False)==0:
    run("python3 -u contrib/mastercoin/tools/regtest_indexer_parity.py --omnicored ./src/omnicored --rust-bin-dir ./rust/target/debug")
 elif pr==1016:
  if native():
   if run("cargo build --locked --manifest-path rust/Cargo.toml -p mastercoin-issuer -p mastercoin-proxy -p mastercoin-shielded --bins",False)==0:
    run("python3 -u rust/crates/mastercoin-issuer/scripts/regtest_pilot.py --omnicored ./src/omnicored --rust-bin-dir ./rust/target/debug")
 elif pr==994:
  run("node web/sovereign-vault-demo/test/smoke.mjs")
  if run("rustup target add wasm32-unknown-unknown",False)==0:
   run("cargo build --locked --manifest-path rust/Cargo.toml -p mastercoin-wasm --target wasm32-unknown-unknown",True)
 elif pr==984:
  run("python3 -m unittest -v contrib/mastercoin/tools/tests/test_signet_pq_try_it.py")
 elif pr in (874,880,1061):
  if native():
   files=(["src/omnicore/test/persistence_load_tests.cpp","src/omnicore/test/rpc_audit_tests.cpp","src/omnicore/test/rpctxobject_tests.cpp","src/omnicore/test/snapshot_tests.cpp"]
          if pr==874 else ["src/omnicore/test/privatetransfer_carrier_tests.cpp"])
   suites=boost(files)
   run(f"./src/test/test_omnicore --run_test={suites} --log_level=test_suite")
   if pr==880:
    if run("cargo build --locked --manifest-path rust/Cargo.toml -p mastercoin-private-sender --bin mcpt-gen",False)==0:
     run('python3 test/functional/test_runner.py -j2 --combinedlogslen=200 omni_privatetransfer.py',env={"MCPT_GEN":str(repo/"rust/target/debug/mcpt-gen")})
   else:
    tests=" ".join(sorted(p.name for p in (repo/"test/functional").glob("omni_*.py")))
    run(f'python3 test/functional/test_runner.py -j"$(nproc)" --combinedlogslen=200 {tests}')
 elif pr==688:
  if native(qt=True):
   run("./src/qt/test/test_omnicore-qt",env={"QT_QPA_PLATFORM":"offscreen"})
 else:
  raise RuntimeError(f"unsupported PR {pr}")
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
