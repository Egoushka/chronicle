"""scripts/enrich-batch.py against a fake OpenAI-compatible endpoint: the verdict, the abort on a refused allowance,
the 0600 rule, --consume, and that no segment text is printed."""
import importlib.util
import json
import os
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "enrich-batch.py"
spec = importlib.util.spec_from_file_location("enrich_batch", SCRIPT)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)

SECRET_TEXT = "SECRET-SEGMENT-TEXT-XYZ"
GOOD = json.dumps({"summary": "s", "topics": ["travel"], "importance": 0.8, "sentiment": 0,
                   "facts": [{"subject": "Anna", "predicate": "lives_in", "object": "Lviv", "confidence": 0.9}],
                   "commitments": []})


class Fake:
    """Answers each call with `reply`, or with `status` for every call from number `refuse_from` on."""
    def __init__(self, reply=GOOD, status=200, refuse_from=None, bad_every=None):
        self.reply, self.status, self.refuse_from, self.bad_every = reply, status, refuse_from, bad_every
        self.bodies = []

    def handler(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.bodies.append(body)
                n = len(fake.bodies)
                if fake.refuse_from and n >= fake.refuse_from:
                    code, content = fake.status, "{}"
                else:
                    code, content = 200, fake.reply
                    if fake.bad_every and n % fake.bad_every == 0:
                        content = "not json"
                payload = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        return H


@pytest.fixture
def endpoint(monkeypatch):
    servers = []

    def start(fake):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), fake.handler())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        monkeypatch.setenv("ENRICH_URL", "http://127.0.0.1:%d/v1" % srv.server_port)
        monkeypatch.setenv("LITELLM_API_KEY", "test-key-not-printed")
        return fake
    yield start
    for srv in servers:
        srv.shutdown()


def write_inputs(path, n=3, mode=0o600):
    items = [{"chat": "chat-a", "started_at": "2026-12-01T10:00:00+00:00", "text": "%s %d" % (SECRET_TEXT, i),
              "stored": {"importance": 0.8, "facts": [{"subject": "Anna", "predicate": "lives_in"}]}}
             for i in range(n)]
    path.write_text(json.dumps({"predicates": ["lives_in", "plans", "likes"], "items": items}))
    os.chmod(path, mode)
    return path


def test_passes_when_replies_match_the_stored_results(tmp_path, endpoint, capsys):
    endpoint(Fake())
    code = batch.main(["--inputs", str(write_inputs(tmp_path / "in.json"))])
    out = capsys.readouterr()
    assert code == 0
    assert "calls 3, parsed 3, facts stored 3, facts produced again 3" in out.out
    assert out.out.splitlines()[-1] == "PASS"


def test_fails_when_replies_do_not_parse(tmp_path, endpoint, capsys):
    endpoint(Fake(bad_every=2))
    code = batch.main(["--inputs", str(write_inputs(tmp_path / "in.json", n=4))])
    assert code == 1
    assert capsys.readouterr().out.splitlines()[-1] == "FAIL"


def test_aborts_at_the_first_refused_allowance(tmp_path, endpoint, capsys):
    fake = endpoint(Fake(status=402, refuse_from=2))
    code = batch.main(["--inputs", str(write_inputs(tmp_path / "in.json"))])
    assert code == 2
    assert len(fake.bodies) == 2
    assert "402" in capsys.readouterr().err


def test_refuses_an_inputs_file_that_is_not_0600(tmp_path, endpoint, capsys):
    fake = endpoint(Fake())
    assert batch.main(["--inputs", str(write_inputs(tmp_path / "in.json", mode=0o644))]) == 4
    assert "0600" in capsys.readouterr().err
    assert fake.bodies == []


def test_consume_deletes_the_inputs_file_and_keep_leaves_it(tmp_path, endpoint):
    endpoint(Fake())
    kept = write_inputs(tmp_path / "kept.json")
    batch.main(["--inputs", str(kept)])
    assert kept.exists()
    consumed = write_inputs(tmp_path / "consumed.json")
    batch.main(["--inputs", str(consumed), "--consume"])
    assert not consumed.exists()


def test_call_limit_stops_at_twenty_requests_when_every_reply_is_500(tmp_path, endpoint, capsys):
    # Client.extract retries a 500 once, so 15 items would be 30 requests without the budget.
    fake = endpoint(Fake(status=500, refuse_from=1))
    code = batch.main(["--inputs", str(write_inputs(tmp_path / "in.json", n=15))])
    out = capsys.readouterr()
    assert len(fake.bodies) == batch.MAX_CALLS == 20
    assert code == 1
    assert "stopped at the call limit of 20 requests" in out.out
    assert out.out.splitlines()[-1] == "FAIL"


def test_unreachable_endpoint_exits_3_and_keeps_the_inputs(tmp_path, monkeypatch, capsys):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("ENRICH_URL", f"http://127.0.0.1:{port}/v1")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-not-printed")
    inputs = write_inputs(tmp_path / "in.json")
    code = batch.main(["--inputs", str(inputs), "--consume"])
    assert code == 3
    assert inputs.exists()
    assert "unreachable" in capsys.readouterr().err


def test_a_list_reply_is_counted_as_unparsed_and_does_not_crash(tmp_path, endpoint, capsys):
    endpoint(Fake(reply=json.dumps([{"summary": "s"}, 1])))
    code = batch.main(["--inputs", str(write_inputs(tmp_path / "in.json", n=2))])
    out = capsys.readouterr().out
    assert code == 1
    assert "calls 2, parsed 0" in out
    assert out.splitlines()[-1] == "FAIL"


def test_refuses_a_model_route_that_is_not_t2_before_any_request(tmp_path, endpoint, capsys):
    fake = endpoint(Fake())
    for model in ("anthropic/claude-haiku-5-5", "opencode/deepseek-v4.1-flash-free", "ovh"):
        code = batch.main(["--inputs", str(write_inputs(tmp_path / "in.json")), "--model", model])
        assert code == 4, model
    assert "not a certified t2 route" in capsys.readouterr().err
    assert fake.bodies == []


def test_refuses_a_key_env_that_is_not_the_chronicle_key(tmp_path, endpoint, monkeypatch, capsys):
    fake = endpoint(Fake())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-printed")
    code = batch.main(["--inputs", str(write_inputs(tmp_path / "in.json")), "--key-env", "ANTHROPIC_API_KEY"])
    assert code == 4
    assert "not a certified t2 key" in capsys.readouterr().err
    assert fake.bodies == []


def test_sends_the_candidate_model_and_the_workers_prompt(tmp_path, endpoint):
    fake = endpoint(Fake())
    batch.main(["--inputs", str(write_inputs(tmp_path / "in.json", n=1))])
    body = fake.bodies[0]
    assert body["model"] == "ovh/Mistral-Small-3.2-24B-Instruct-2506"
    assert body["response_format"] == {"type": "json_object"}
    assert "Return ONE JSON object" in body["messages"][0]["content"]


def test_no_segment_text_is_printed(tmp_path, endpoint, capsys):
    endpoint(Fake(bad_every=1))
    batch.main(["--inputs", str(write_inputs(tmp_path / "in.json", n=2))])
    out = capsys.readouterr()
    assert SECRET_TEXT not in out.out and SECRET_TEXT not in out.err
