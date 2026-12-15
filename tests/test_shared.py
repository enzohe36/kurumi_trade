import stat
import threading
import time

import pytest

from kurumi_trade import shared


@pytest.fixture
def sdir(tmp_path, monkeypatch):
    monkeypatch.setenv("TT_SESSION_DIR", str(tmp_path))
    return tmp_path


def counter(answers):
    calls = []

    def fetch():
        calls.append(1)
        a = answers[len(calls) - 1]
        if isinstance(a, Exception):
            raise a
        return a
    return fetch, calls


def test_a_fresh_answer_is_shared_and_an_old_one_fetched_again(sdir):
    fetch, calls = counter([{"n": 1}, {"n": 2}])
    a, t1 = shared.get("/watchlists", 2.0, fetch=fetch)
    b, t2 = shared.get("/watchlists", 2.0, fetch=fetch)
    assert a == b == {"n": 1} and t1 == t2 and len(calls) == 1
    c, _ = shared.get("/watchlists", 0.0, fetch=fetch)  # older than max_age: fetched
    assert c == {"n": 2} and len(calls) == 2
    files = list((sdir / "shared").iterdir())
    assert len(files) == 1 and stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE((sdir / "shared").stat().st_mode) == 0o700


def test_since_wants_an_answer_from_after_it(sdir):
    fetch, calls = counter([{"n": 1}, {"n": 2}])
    shared.get("/watchlists", 30.0, fetch=fetch)
    a, t = shared.get("/watchlists", 30.0, since=time.time() + 0.001, fetch=fetch)
    assert a == {"n": 2} and len(calls) == 2
    b, _ = shared.get("/watchlists", 30.0, since=t, fetch=fetch)  # that answer will do
    assert b == {"n": 2} and len(calls) == 2


def test_paths_are_kept_apart_and_failures_not_kept(sdir):
    fetch, calls = counter([OSError("down"), {"q": 1}, {"q": 2}])
    with pytest.raises(OSError):
        shared.get("/market-data/by-type?equity=F", 2.0, fetch=fetch)
    assert shared.get("/market-data/by-type?equity=F", 2.0, fetch=fetch)[0] == {"q": 1}
    assert shared.get("/market-data/by-type?equity=AAPL", 2.0, fetch=fetch)[0] == {"q": 2}
    assert len(calls) == 3


def test_a_caller_waits_for_a_fetch_in_progress_and_takes_its_answer(sdir):
    started, calls = threading.Event(), []

    def slow():
        calls.append(1)
        started.set()
        time.sleep(0.2)
        return {"n": len(calls)}
    out = []
    th = threading.Thread(target=lambda: out.append(shared.get("/x", 2.0, fetch=slow)[0]))
    th.start()
    started.wait(1)
    out.append(shared.get("/x", 2.0, fetch=slow)[0])
    th.join()
    assert out == [{"n": 1}, {"n": 1}] and len(calls) == 1


def test_without_a_session_dir_every_call_fetches(monkeypatch):
    monkeypatch.delenv("TT_SESSION_DIR", raising=False)
    fetch, calls = counter([{"n": 1}, {"n": 2}])
    assert shared.get("/x", 60.0, fetch=fetch)[0] == {"n": 1}
    assert shared.get("/x", 60.0, fetch=fetch)[0] == {"n": 2}
