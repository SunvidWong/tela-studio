import json
import sys
import threading

import pytest

from app.engine.base import CancelToken
from app.jobs.subprocess_runner import SubprocessError, run_process

PY = sys.executable


def test_list_args_not_shell_interpreted():
    nasty = "a b; echo INJECTED && $HOME `id`"
    r = run_process([PY, "-c", "import sys, json; print(json.dumps(sys.argv[1:]))", nasty, "two words"])
    assert r.ok and json.loads(r.stdout) == [nasty, "two words"]


def test_rejects_shell_strings_and_empty():
    for bad in ("echo hi", [], b"x", [PY, 5]):
        with pytest.raises(SubprocessError):
            run_process(bad)


def test_env_injection_and_hook():
    code = "import os; print(os.environ.get('TELA_OUTPUT_DIR'), os.environ.get('HOOKED'), os.environ.get('GONE'))"
    r = run_process(
        [PY, "-c", code],
        env={"TELA_OUTPUT_DIR": "D:/out", "GONE": "x"},
        env_hook=lambda e: {**{k: v for k, v in e.items() if k != "GONE"}, "HOOKED": "1"},
    )
    assert r.stdout.split() == ["D:/out", "1", "None"]


def test_isolated_env():
    r = run_process([PY, "-c", "import os; print(sorted(k for k in os.environ if k.startswith('MY_')))"], inherit_env=False, env={"MY_A": "1"})
    assert r.stdout.strip() == "['MY_A']"


def test_nonzero_exit_and_stderr():
    r = run_process([PY, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"])
    assert r.returncode == 3 and r.stderr == "boom" and not r.ok


def test_timeout_kills_process():
    r = run_process([PY, "-c", "import time; time.sleep(30)"], timeout=0.3)
    assert r.timed_out and not r.ok and r.duration < 10


def test_cancel_kills_process():
    token = CancelToken()
    threading.Timer(0.2, token.cancel).start()
    r = run_process([PY, "-c", "import time; time.sleep(30)"], cancel=token)
    assert r.cancelled and r.duration < 10


def test_output_truncation_does_not_block():
    r = run_process([PY, "-c", "print('x' * 500000)"], max_output=1000)
    assert r.truncated and len(r.stdout) == 1000 and r.returncode == 0


def test_cwd(tmp_path):
    r = run_process([PY, "-c", "import os; print(os.getcwd())"], cwd=tmp_path)
    assert r.stdout.strip().endswith(tmp_path.name)
