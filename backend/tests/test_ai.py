"""The team's own AI provider: off means nothing is sent, the key stays here, and answers are only proposals.

A small server on this machine plays the provider, speaking the two formats the SDKs expect."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import ai, aiprovider, aitasks, netguard, store
from test_enterprise import H, _login, _setup
from test_enterprise import client, app_db  # noqa: F401
from test_governance import P, manifest
from test_semantic_sql import project as metric_project  # noqa: F401

KEY = "sk-test-key-1234567890"


class Provider:
    """What was asked (`seen`), and what to answer (`answers`, the last one repeats)."""

    def __init__(self):
        self.seen, self.answers, self.status, self.stop, self.usage, self.gone = [], ["Hello"], 200, None, True, False
        self.thought, self.refuse = "", ""  # what it says about its thinking; a word in the request it answers with 400
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body, kind="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.seen.append({"path": self.path, "headers": dict(self.headers)})
                self._send(200, json.dumps({"object": "list", "data": [{"id": "model-b", "object": "model"}, {"id": "model-a", "object": "model"}],
                                            "has_more": False}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append({"path": self.path, "headers": dict(self.headers), "body": body})
                if outer.refuse and outer.refuse in json.dumps(body):
                    return self._send(400, json.dumps({"error": {"message": "thinking is not supported by this model", "type": "x"}}).encode())
                if outer.status != 200:
                    location = {"error": {"message": f"wrong key {KEY}", "type": "x"}}
                    return self._send(outer.status, json.dumps(location).encode())
                text = outer.answers.pop(0) if len(outer.answers) > 1 else outer.answers[0]
                pieces = [text[i:i + 7] for i in range(0, len(text), 7)]
                claude = self.path.endswith("/messages")
                events = self._claude(pieces) if claude else self._responses(pieces) if self.path.endswith("/responses") else self._openai(pieces)
                self._send(200, "".join(events).encode(), "text/event-stream")

            def _claude(self, pieces):
                usage = {"input_tokens": 100, "output_tokens": 1}
                yield self._e("message_start", {"message": {"id": "m", "type": "message", "role": "assistant", "model": "m", "content": [],
                                                            "stop_reason": None, "stop_sequence": None, "usage": usage}})
                if outer.thought:
                    yield self._e("content_block_start", {"index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
                    yield self._e("content_block_delta", {"index": 0, "delta": {"type": "thinking_delta", "thinking": outer.thought}})
                    yield self._e("content_block_delta", {"index": 0, "delta": {"type": "signature_delta", "signature": "s"}})
                    yield self._e("content_block_stop", {"index": 0})
                at = 1 if outer.thought else 0
                yield self._e("content_block_start", {"index": at, "content_block": {"type": "text", "text": ""}})
                for p in pieces:
                    yield self._e("content_block_delta", {"index": at, "delta": {"type": "text_delta", "text": p}})
                yield self._e("content_block_stop", {"index": at})
                yield self._e("message_delta", {"delta": {"stop_reason": outer.stop or "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 20}})
                yield self._e("message_stop", {})

            @staticmethod
            def _e(name, data):
                return f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"

            def _responses(self, pieces):
                base = {"id": "r", "object": "response", "created_at": 1, "model": "m", "output": [], "parallel_tool_calls": False, "tool_choice": "auto", "tools": []}
                n = {"item_id": "i", "output_index": 0, "sequence_number": 1}
                yield self._e("response.reasoning_summary_text.delta", {**n, "summary_index": 0, "delta": outer.thought})
                for p in pieces:
                    yield self._e("response.output_text.delta", {**n, "content_index": 0, "delta": p, "logprobs": []})
                usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 5}}
                yield self._e("response.completed", {"sequence_number": 2, "response": {**base, "status": "completed", "usage": usage}})

            def _openai(self, pieces):
                def chunk(**more):
                    return "data: " + json.dumps({"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m", "choices": [], **more}) + "\n\n"
                if outer.thought:
                    yield chunk(choices=[{"index": 0, "delta": {"reasoning": outer.thought}, "finish_reason": None}])
                for p in pieces:
                    yield chunk(choices=[{"index": 0, "delta": {"content": p}, "finish_reason": None}])
                yield chunk(choices=[{"index": 0, "delta": {}, "finish_reason": outer.stop or "stop"}])
                if outer.usage:
                    yield chunk(usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120})
                yield "data: [DONE]\n\n"

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def asked(self):
        """The latest question, as one text."""
        body = self.seen[-1]["body"]
        return str(body.get("system") or "") + "\n".join(m["content"] for m in body["messages"])


@pytest.fixture()
def provider(monkeypatch):
    monkeypatch.setenv("ELTMO_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.setattr(aiprovider, "_SILENT", set())
    p = Provider()
    yield p
    p.server.shutdown()
    p.server.server_close()


@pytest.fixture()
def shop(client, tmp_path):  # noqa: F811
    folder = tmp_path / "shop"
    (folder / "target").mkdir(parents=True)
    (folder / "models").mkdir()
    (folder / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\nprofile: shop\n")
    (folder / "models" / "customers.sql").write_text("select 1 as id")
    (folder / "target" / "manifest.json").write_text(json.dumps(manifest()))
    _setup(client)
    assert client.post("/api/users", headers=H, json={"username": "cora", "role": "consumer", "password": "password-123"}).status_code == 201
    return client.post("/api/projects", headers=H, json={"path": str(folder)}).json()["id"]


def on(client, provider, **more):  # noqa: F811
    res = client.put("/api/ai-settings", headers=H, json={"enabled": True, "provider": "custom", "base_url": provider.url, "model": "m", "key": KEY, **more})
    assert res.status_code == 200, res.text
    return res.json()


def events(res):
    assert res.status_code == 200, res.text
    return [json.loads(line) for line in res.text.splitlines()]


def last(res):
    return events(res)[-1]


def used():
    """The count is written just after the answer."""
    for _ in range(100):
        rows = store.ai_usage(ai.month_start())
        if rows:
            return rows
        time.sleep(0.02)
    return []


def ask_edit(c, pid, question="Rename id", path="models/customers.sql", content="select 1 as id"):
    return c.post(f"/api/projects/{pid}/ai/edit", headers=H, json={"path": path, "content": content, "question": question})


def test_off_sends_nothing_and_shows_nothing(client, shop, provider):  # noqa: F811
    assert client.get(f"/api/projects/{shop}/ai").json() == {"enabled": False, "features": dict.fromkeys(ai.FEATURES, False)}
    on(client, provider, enabled=False)
    calls = [("edit", {"path": "models/customers.sql", "content": "x", "question": "y"}), ("docs", {"uid": P + "customers"}),
             ("explore", {"question": "y"}), ("sql", {"question": "y"})]
    for name, body in calls:
        res = client.post(f"/api/projects/{shop}/ai/{name}", headers=H, json=body)
        assert res.status_code == 403 and "turned off" in res.json()["detail"]
    on(client, provider, features={"develop": False})
    assert ask_edit(client, shop).status_code == 403
    on(client, provider)
    client.put(f"/api/projects/{shop}/ai-settings", headers=H, json={"mode": "off"})
    assert ask_edit(client, shop).status_code == 403
    assert not client.get(f"/api/projects/{shop}/ai").json()["enabled"]
    assert provider.seen == [] and used() == []


def test_the_key_never_comes_back_and_never_follows_a_new_address(client, shop, provider):  # noqa: F811
    got = on(client, provider)
    assert got["has_key"] and got["missing"] is None and KEY not in json.dumps(got)
    stored = store.secrets_with_prefix("AI_KEY_GLOBAL")["AI_KEY_GLOBAL"]
    assert KEY not in stored
    assert KEY not in json.dumps(client.get("/api/audit").json()) and "key replaced" in json.dumps(client.get("/api/audit").json())
    # testing or listing models at another address may not use the stored key
    elsewhere = {"provider": "custom", "base_url": provider.url + "/other", "model": "m"}
    client.post("/api/ai-settings/models", headers=H, json=elsewhere)
    assert KEY not in json.dumps(provider.seen)
    assert client.post("/api/ai-settings/models", headers=H, json={}).json() == ["model-a", "model-b"]
    assert KEY in json.dumps(provider.seen[-1])
    # a change of model keeps the key; a change of address forgets it
    assert client.put("/api/ai-settings", headers=H, json={"model": "m2"}).json()["has_key"]
    assert not client.put("/api/ai-settings", headers=H, json={"base_url": provider.url + "/other"}).json()["has_key"]
    provider.status = 401
    res = client.post("/api/ai-settings/test", headers=H, json={"provider": "custom", "base_url": provider.url, "model": "m", "key": KEY})
    assert res.status_code == 400 and "did not accept the API key" in res.json()["detail"]
    provider.status = 400
    res = client.post("/api/ai-settings/test", headers=H, json={"provider": "custom", "base_url": provider.url, "model": "m", "key": KEY})
    assert res.status_code == 400 and KEY not in res.text


@pytest.mark.parametrize("body", [
    {"provider": "nope"}, {"provider": "custom", "base_url": "file:///etc/passwd"}, {"provider": "custom", "base_url": "http://a:b@host/v1"},
    {"provider": "azure", "place": "evil.com/x"}, {"provider": "azure", "place": "evil.com#"}, {"provider": "bedrock", "place": "us-east-1.evil.com/"},
    {"min_role": "nobody"}, {"monthly_tokens": -1}, {"provider": "openai", "key": "with\nnewline"}, {"provider": "openai", "key": "${vault:a#b}"},
])
def test_settings_that_make_no_sense_are_refused(client, shop, body):  # noqa: F811
    assert client.put("/api/ai-settings", headers=H, json=body).status_code == 400
    assert not client.get("/api/ai-settings").json()["enabled"]


def test_who_may_set_it_up_and_who_may_use_it(client, shop, provider):  # noqa: F811
    from app import main

    val, dev, cora = (_login(main.app, n, "password-123") for n in ("val", "dev", "cora"))
    on(client, provider)
    for c in (val, dev, cora):
        assert c.get("/api/ai-settings").status_code == 403
        assert c.put("/api/ai-settings", headers=H, json={"enabled": False}).status_code == 403
        assert c.get(f"/api/projects/{shop}/ai-settings").status_code == 403
        assert c.put(f"/api/projects/{shop}/ai-settings", headers=H, json={"mode": "off"}).status_code == 403
        assert c.post(f"/api/projects/{shop}/ai-settings/models", headers=H, json={}).status_code == 403
    seen = val.get(f"/api/projects/{shop}/ai").json()["features"]
    assert seen["sql"] and seen["failures"] and not seen["develop"]
    assert ask_edit(val, shop).status_code == 403  # changes files: developers only
    assert ask_edit(cora, shop).status_code == 403
    provider.answers = ["Here.\n```sql\nselect * from {{ ref('customers') }}\n```"]
    assert last(val.post(f"/api/projects/{shop}/ai/sql", headers=H, json={"question": "all customers"}))["sql"]
    on(client, provider, min_role="developer")
    assert val.post(f"/api/projects/{shop}/ai/sql", headers=H, json={"question": "all customers"}).status_code == 403
    assert not val.get(f"/api/projects/{shop}/ai").json()["enabled"]


def test_a_project_brings_its_own_provider(client, shop, provider):  # noqa: F811
    base = f"/api/projects/{shop}/ai-settings"
    res = client.put(base, headers=H, json={"mode": "own", "provider": "custom", "base_url": provider.url, "model": "ours", "key": KEY})
    assert res.status_code == 200 and KEY not in res.text and res.json()["shared"] is None
    assert ask_edit(client, shop).status_code == 403  # the switch of the installation wins
    client.put("/api/ai-settings", headers=H, json={"enabled": True})
    provider.answers = ["It selects one."]
    assert last(ask_edit(client, shop, "What does this do?"))["text"] == "It selects one."
    assert provider.seen[-1]["body"]["model"] == "ours"
    assert used()[0]["own"] == 1 and store.ai_tokens(ai.month_start()) == 0 and store.ai_tokens(ai.month_start(), shop) == 120
    # a reference could name any secret in the company's vault
    assert "admin of the whole installation" in client.put(base, headers=H, json={"key": "${vault:secret/x#y}"}).json()["detail"]
    client.delete(f"/api/projects/{shop}", headers=H)
    assert store.secrets_with_prefix("AI_KEY_P") == {} and store.get_setting(f"ai:project:{shop}") is None and store.ai_usage("2000") == []


def test_a_change_to_a_file_is_a_proposal(client, shop, provider, tmp_path):  # noqa: F811
    on(client, provider)
    provider.answers = ["I renamed id to customer_id.\n<file>\nselect 1 as customer_id\n</file>"]
    got = events(ask_edit(client, shop))
    assert got[-1]["content"] == "select 1 as customer_id\n" and got[-1]["text"] == "I renamed id to customer_id." and got[-1]["problem"] is None
    assert "<file" not in "".join(e.get("text", "") for e in got if e["type"] == "text")
    assert (tmp_path / "shop" / "models" / "customers.sql").read_text() == "select 1 as id"
    assert "select 1 as id" in provider.asked and "ref('orders')" in provider.asked
    # broken YAML is offered with a warning, a half file not at all
    provider.answers = ["Done.\n<file>\nmodels: [\n</file>"]
    assert "not valid YAML" in last(ask_edit(client, shop, path="models/schema.yml", content="models: []"))["problem"]
    provider.answers = ["Done.\n<file>\nselect 1"]
    assert last(ask_edit(client, shop))["type"] == "error"
    provider.answers, provider.stop = ["I will"], "length"
    assert "cut off" in last(ask_edit(client, shop))["message"]
    provider.stop = "content_filter"
    assert "declined" in last(ask_edit(client, shop))["message"]


@pytest.mark.parametrize("path, content", [
    ("profiles.yml", "x: 1"), ("seeds/people.csv", "a,b"), (".dlt/secrets.toml", "a = 1"), ("../outside.sql", "select 1"),
    ("models/a.sql", "select '" + "x" * 130_000 + "'"), ("models/a.sql", "select 'warehouse-password-1'")])
def test_what_is_never_sent(client, shop, provider, path, content):  # noqa: F811
    from app import secrets_store

    secrets_store.put(f"ELTMO_SECRET_P{shop}_DEV_PASSWORD", "warehouse-password-1")
    on(client, provider)
    assert ask_edit(client, shop, path=path, content=content).status_code == 400
    assert provider.seen == []


def test_values_in_errors_are_taken_out(client, shop):  # noqa: F811
    from app import secrets_store

    secrets_store.put(f"ELTMO_SECRET_P{shop}_DEV_PASSWORD", "warehouse-password-1")
    text = ("duplicate key value violates unique constraint\nDETAIL:  Key (email)=(ann@example.com) already exists.\n"
            "DETAIL:  Failing row contains (17, Ann Smith, null).\n"
            'invalid input syntax for type integer: "4111 1111"\n'
            "Conversion Error: Could not convert string 'Jane Roe' to INT32\n"
            "Numeric value 'Bob Poe' is not recognized\n"
            "connect postgresql://bo:hunter22@db/x with warehouse-password-1")
    out = aitasks.scrub(text, shop)
    for private in ("ann@", "Ann Smith", "4111", "Jane Roe", "Bob Poe", "hunter22", "warehouse-password-1"):
        assert private not in out, out
    assert "Key (email)=" in out and "type integer" in out


def test_a_failed_run_is_explained(client, shop, provider):  # noqa: F811
    from app import main

    on(client, provider)
    run = store.create_run(shop, "dbt run --select customers")
    ok = store.create_run(shop, "dbt run")
    with store.connect() as conn:
        conn.execute("UPDATE runs SET status = 'success' WHERE id = ?", (ok,))
    with store.connect() as conn:
        conn.execute("UPDATE runs SET status = 'error' WHERE id = ?", (run,))
        conn.execute("INSERT INTO run_nodes (run_id, unique_id, resource_type, status, message) VALUES (?, ?, 'model', 'error', ?)",
                     (run, P + "customers", "Database Error: column \"idd\" does not exist, owner ann@example.com"))
    provider.answers = ["### What happened\nThe model asks for idd."]
    got = events(client.post(f"/api/runs/{run}/ai/explain", headers=H))
    assert "".join(e.get("text", "") for e in got).startswith("### What happened") and got[-1]["type"] == "done"
    assert "idd" in provider.asked and "ann@" not in provider.asked
    assert client.post(f"/api/runs/{ok}/ai/explain", headers=H).status_code == 400
    assert client.post("/api/runs/999/ai/explain", headers=H).status_code == 404
    cora = _login(main.app, "cora", "password-123")
    assert cora.post(f"/api/runs/{run}/ai/explain", headers=H).status_code == 403


def test_descriptions_are_drafted_for_columns_that_exist(client, shop, provider):  # noqa: F811
    on(client, provider)
    provider.answers = ["no json", 'Sure: {"description": "One row per customer.", "columns": {"EMAIL": "Where to write.", "made_up": "x"}}']
    got = last(client.post(f"/api/projects/{shop}/ai/docs", headers=H, json={"uid": P + "customers"}))
    assert got["description"] == "One row per customer." and got["columns"] == {"email": "Where to write."}
    assert len(provider.seen) == 2 and "cannot be used" in provider.asked


def test_a_query_must_only_read_and_name_real_models(client, shop, provider):  # noqa: F811
    on(client, provider)

    def ask(*answers):
        provider.answers = list(answers)
        return last(client.post(f"/api/projects/{shop}/ai/sql", headers=H, json={"question": "customers", "sql": ""}))

    good = "All of them.\n```sql\nselect * from {{ ref('customers') }};\n```"
    assert ask(good) == {"type": "done", "sql": "select * from {{ ref('customers') }}", "says": "All of them."}
    assert ask("```sql\nselect * from {{ ref('ghosts') }}\n```", good)["sql"]
    assert "ghosts" in ask("```sql\nselect * from {{ ref('ghosts') }}\n```")["message"]
    assert "read-only" in ask("```sql\ndrop table customers\n```")["message"]
    assert ask("```sql\nselect {{ env_var('X') }}\n```")["type"] == "error"
    assert ask("There is no such data.")["sql"] is None


def test_limit_and_count(client, shop, provider):  # noqa: F811
    on(client, provider, monthly_tokens=100)
    events(ask_edit(client, shop))
    row = used()[0]
    assert (row["input_tokens"], row["output_tokens"], row["requests"], row["failed"], row["feature"]) == (100, 20, 1, 0, "develop")
    assert ask_edit(client, shop).status_code == 429 and len(provider.seen) == 1
    assert client.get("/api/ai-settings").json()["used_this_month"] == 120
    on(client, provider, monthly_tokens=0)
    provider.usage = False  # a server that does not count
    assert events(ask_edit(client, shop))[-1]["type"] == "done"


def test_a_provider_that_fails(client, shop, provider):  # noqa: F811
    on(client, provider)
    provider.status = 404
    assert "no model called m" in last(ask_edit(client, shop))["message"]
    assert used()[0]["failed"] == 1
    provider.server.shutdown()
    provider.server.server_close()
    assert "Could not reach" in last(ask_edit(client, shop))["message"]


def test_claude_speaks_its_own_format(client, shop, provider, monkeypatch):  # noqa: F811
    monkeypatch.setitem(aiprovider._BASE, "anthropic", provider.url.removesuffix("/v1"))
    assert client.put("/api/ai-settings", headers=H, json={"enabled": True, "provider": "anthropic", "model": "claude-opus-5-6", "key": KEY}).status_code == 200
    assert client.post("/api/ai-settings/test", headers=H, json={}).json()["ok"]
    provider.answers = ["It selects one."]
    assert last(ask_edit(client, shop, "Explain"))["text"] == "It selects one."
    sent = provider.seen[-1]
    assert sent["path"] == "/v1/messages" and KEY in str(sent["headers"])
    assert not {"temperature", "top_p"} & set(sent["body"]) and sent["body"]["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert used()[0]["input_tokens"] == 100
    provider.stop = "refusal"
    assert "declined" in last(ask_edit(client, shop, "Explain"))["message"]


def test_private_addresses_are_refused_also_when_the_name_changes(client, shop, provider, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ELTMO_ALLOW_PRIVATE_URLS", "false")
    on(client, provider)
    assert "private network" in last(ask_edit(client, shop))["message"] and provider.seen == []
    res = client.post("/api/ai-settings/models", headers=H, json={"provider": "custom", "base_url": "http://169.254.169.254/v1", "model": "m"})
    assert res.status_code == 400 and "not allowed" in res.json()["detail"]
    # public when it is checked, private when it is connected to
    monkeypatch.setattr(netguard, "check", lambda *a, **k: None)
    assert "private network" in last(ask_edit(client, shop))["message"] and provider.seen == []


def test_a_question_becomes_metrics_and_fields(client, shop, provider, metric_project, monkeypatch):  # noqa: F811
    from app import main

    monkeypatch.setattr(main, "_project", lambda _pid: {**metric_project, "id": shop})
    on(client, provider)

    def ask(*answers):
        provider.answers = [a if isinstance(a, str) else json.dumps(a) for a in answers]
        return last(client.post(f"/api/projects/{shop}/ai/explore", headers=H, json={"question": "revenue of NORTH by month"}))

    good = {"values": ["revenue"], "rows": [{"name": "metric_time", "grain": "month"}], "says": "Revenue per month",
            "filters": [{"field": "customer__region", "op": "is", "values": ["NORTH"]}, {"field": "metric_time", "op": "last", "n": 3, "unit": "month"}]}
    got = ask(good)
    assert got["type"] == "done", got
    assert got["spec"]["filters"][0]["values"] == ["north"] and got["says"] == "Revenue per month"  # as the data spells it
    assert "revenue" in provider.asked and "north" not in provider.asked  # the values of a field stay here
    assert ask({"values": ["profit"]}, good)["spec"]["values"] == ["revenue"]
    assert "profit" in ask({"values": ["profit"]})["message"]
    assert ask({"cannot": "There is no metric for weather."}) == {"type": "done", "cannot": "There is no metric for weather."}


# ---- how an answer came about ----------------------------------------------------------------------------------

def thinking(res):
    return "".join(e["text"] for e in events(res) if e["type"] == "thinking")


def looked(res):
    return [(i["kind"], i["name"]) for i in [e for e in events(res) if e["type"] == "looked"][-1]["items"]]


def test_the_thinking_is_shown_apart_from_the_answer(client, shop, provider, monkeypatch):  # noqa: F811
    on(client, provider)
    provider.thought, provider.answers = "First I look at id.", ["It selects one."]
    res = ask_edit(client, shop, "Explain")
    assert thinking(res) == "First I look at id." and last(res)["text"] == "It selects one."
    assert ("file", "models/customers.sql") in looked(res)

    monkeypatch.setitem(aiprovider._BASE, "anthropic", provider.url.removesuffix("/v1"))
    monkeypatch.setitem(aiprovider._BASE, "openai", provider.url)
    for name, path in (("anthropic", "/v1/messages"), ("openai", "/v1/responses")):
        client.put("/api/ai-settings", headers=H, json={"provider": name, "model": "m", "key": KEY})
        res = ask_edit(client, shop, "Explain")
        assert thinking(res) == "First I look at id." and last(res)["text"] == "It selects one."
        assert provider.seen[-1]["path"] == path
    assert provider.seen[-1]["body"]["store"] is False  # OpenAI would keep it otherwise


@pytest.mark.parametrize(("name", "word", "path"), [("anthropic", "adaptive", "/v1/messages"), ("openai", "summary", "/v1/chat/completions"),
                                                    ("google", "include_thoughts", "/v1/chat/completions")])
def test_a_model_without_thinking_to_share_still_answers(client, shop, provider, monkeypatch, name, word, path):  # noqa: F811
    monkeypatch.setitem(aiprovider._BASE, name, provider.url.removesuffix("/v1") if name == "anthropic" else provider.url)
    client.put("/api/ai-settings", headers=H, json={"enabled": True, "provider": name, "model": "m", "key": KEY})
    provider.refuse, provider.answers = word, ["It selects one."]
    assert last(ask_edit(client, shop, "Explain"))["text"] == "It selects one."
    assert provider.seen[-1]["path"] == path and len(provider.seen) == 2
    ask_edit(client, shop, "Explain")
    assert len(provider.seen) == 3  # it is remembered


@pytest.mark.parametrize("size", [1, 3, 1000])
def test_thinking_between_tags_is_not_part_of_the_answer(size):
    def split(text):
        tags, out = aiprovider._Tags(), []
        for i in range(0, len(text), size):
            out += tags.feed(text[i:i + size])
        out += tags.end()
        return "".join(p for p in out if isinstance(p, aiprovider.Thought)), "".join(p for p in out if not isinstance(p, aiprovider.Thought))

    assert split("<think>a < b</think>\n<file>x</file>") == ("a < b", "\n<file>x</file>")
    assert split("<thought>a</thought><thought>b</thought>c <think>") == ("ab", "c <think>")
    assert split("<file>x <think>y</think></file>") == ("", "<file>x <think>y</think></file>")
    assert split("<thi") == ("", "<thi")


# ---- what the team wrote down for the AI ------------------------------------------------------------------------

def guide(client, shop):  # noqa: F811
    from pathlib import Path
    root = Path(store.get_project(shop)["path"])
    (root / "AGENTS.md").write_text("Names of dates end in _on. Token: sup3r-secret-value\n")
    for name, about, text in (("staging-models", "Use when building a staging model", "Rename, cast, nothing else."),
                              ("tests", "Use when adding tests", "Test every key.")):
        folder = root / ".agents" / "skills" / name
        (folder / "references").mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {about}\n---\n{text}\n")
        (folder / "references" / "more.md").write_text(f"More about {name}.")
    return root


def test_instructions_are_always_sent_and_skills_when_they_fit(client, shop, provider):  # noqa: F811
    from app import secrets_store
    guide(client, shop)
    secrets_store.put(f"ELTMO_SECRET_P{shop}_X", "sup3r-secret-value")
    on(client, provider)
    provider.answers = ['{"use": ["staging-models", "staging-models/references/more.md", "nope", "../x"]}', "Fine."]
    res = ask_edit(client, shop, "Make this a staging model")
    choice, sent = provider.seen[0]["body"]["messages"], provider.seen[1]["body"]["messages"][0]["content"]
    assert "Use when adding tests" in choice[1]["content"] and "Test every key" not in choice[1]["content"]
    assert "end in _on" in sent and "sup3r-secret-value" not in str(provider.seen) and "Rename, cast" in sent and "More about staging-models" in sent and "Test every key" not in sent
    assert sent.index("Use only models") < sent.index("changes nothing about the rules above") < sent.index("Rename, cast")
    assert looked(res)[-3:] == [("instructions", "AGENTS.md"), ("skill", "staging-models"), ("skill", "staging-models/references/more.md")]
    assert last(res)["text"] == "Fine."
    # a choice that cannot be read, or no choice, is no reason to give no answer
    provider.answers = ["I like all of them", "Fine."]
    assert last(ask_edit(client, shop))["text"] == "Fine." and "Rename, cast" not in provider.asked


def test_a_link_in_a_skill_brings_in_nothing_from_elsewhere(client, shop, provider, tmp_path):  # noqa: F811
    from app import aiskills
    root = guide(client, shop)
    (tmp_path / "outside.md").write_text("private outside")
    (root / "profiles.yml").write_text("password: private inside")
    skill = root / ".agents" / "skills" / "tests"
    (skill / "references" / "out.md").symlink_to(tmp_path / "outside.md")
    (skill / "references" / "in.md").symlink_to(root / "profiles.yml")
    (root / ".agents" / "skills" / "linked").symlink_to(tmp_path)
    found = aiskills.load({"path": str(root)})
    assert [s.name for s in found.skills] == ["staging-models", "tests"] and list(found.skills[1].more) == ["references/more.md"]
    (root / "AGENTS.md").unlink()
    (root / "AGENTS.md").symlink_to(root / "profiles.yml")
    assert aiskills.load({"path": str(root)}).instructions == ""


def test_a_skill_with_a_mistake_says_so_and_is_not_used(client, shop):  # noqa: F811
    from app import aiskills
    root = guide(client, shop)
    for name, text in (("Bad Name", "---\ndescription: x\n---\ny"), ("empty", "---\ndescription: x\n---\n"), ("no-head", "text"),
                       ("no-about", "---\nname: no-about\n---\ny"), ("wrong", "---\n: [\n---\ny")):
        (root / ".agents" / "skills" / name).mkdir()
        (root / ".agents" / "skills" / name / "SKILL.md").write_text(text)
    (root / ".agents" / "skills" / "nothing").mkdir()
    got = client.get(f"/api/projects/{shop}/ide/skills").json()
    assert {s["name"] for s in got["skills"] if not s["problem"]} == {"staging-models", "tests"} and len(got["skills"]) == 8
    assert got["instructions"] == "AGENTS.md"
    assert all(s.problem or s.text for s in aiskills.load({"path": str(root)}).skills)


def test_starter_skills_become_files_of_the_project(client, shop):  # noqa: F811
    url = f"/api/projects/{shop}/ide/skills"
    names = [s["name"] for s in client.get(url).json()["starters"]]
    assert "adding-dbt-unit-test" in names
    path = client.post(url, headers=H, json={"name": "adding-dbt-unit-test"}).json()["path"]
    assert path == ".agents/skills/adding-dbt-unit-test/SKILL.md"
    paths = {f["path"] for f in client.get(f"/api/projects/{shop}/ide/tree").json()}
    assert {path, ".agents/skills/adding-dbt-unit-test/LICENSE.txt"} <= paths
    assert client.post(url, headers=H, json={"name": "adding-dbt-unit-test"}).status_code == 400
    assert client.post(url, headers=H, json={"name": "../../x"}).status_code == 400
    got = client.get(url).json()
    assert got["skills"][0]["problem"] is None and "adding-dbt-unit-test" not in [s["name"] for s in got["starters"]]
    cora = _login(client.app, "cora", "password-123")
    assert cora.post(url, headers=H, json={"name": names[-1]}).status_code == 403


# ---- data products ------------------------------------------------------------------------------------------------

def _product(folder, name, models, **more):
    (folder / "products").mkdir(exist_ok=True)
    (folder / "products" / f"{name}.yml").write_text(json.dumps({"kind": "DataProduct", "name": name, "models": models, **more}))


def test_a_question_to_a_product_stays_inside_it(client, shop, provider, metric_project, monkeypatch):  # noqa: F811
    from pathlib import Path

    from app import main

    folder = Path(metric_project["path"])
    monkeypatch.setattr(main, "_project", lambda _pid: {**metric_project, "id": shop})
    _product(folder, "sales", ["orders"], title="Sales", description="Every order")
    _product(folder, "both", ["orders", "customers"])
    _product(folder, "people", ["customers"])
    on(client, provider)

    def ask(product, *answers, who=None):
        provider.answers = [json.dumps(a) for a in answers]
        return (who or client).post(f"/api/projects/{shop}/ai/explore", headers=H, json={"question": "revenue by region", "product": product})

    try:
        by_status = {"values": ["revenue"], "rows": [{"name": "order__status"}], "says": "Revenue per status"}
        by_region = {"values": ["revenue"], "rows": [{"name": "customer__region"}], "says": "Revenue per region"}
        assert last(ask("sales", by_status))["spec"]["values"] == ["revenue"]
        assert "Every order" in provider.asked and "order__status" in provider.asked and "customer__region" not in provider.asked
        # the region lives in a model of someone else: not listed, and not accepted either
        assert last(ask("sales", by_region))["type"] == "error"
        assert last(ask("both", by_region))["spec"]["rows"][0]["name"] == "customer__region"
        assert looked(ask("both", by_region))[-1][1].endswith("of the data product both")
        assert ask("people", by_region).status_code == 400  # no metrics of its own
        assert ask("ghost", by_region).status_code == 400
        listed = client.get(f"/api/projects/{shop}/products/sales", headers=H).json()["metrics"]
        assert {"unique_id": "metric.shop.revenue", "name": "revenue", "label": "Revenue", "description": "Paid orders", "how": "Sum of amount"} in listed
        assert {x["name"]: x["how"] for x in listed}["average_order_value"] == "Revenue divided by Orders placed"
        assert {"revenue_growth", "average_order_value"} <= {x["name"] for x in listed}  # metrics made from metrics
        assert client.get(f"/api/projects/{shop}/products/people", headers=H).json()["metrics"] == []
        assert last(ask("sales", by_status, who=_login(client.app, "val", "password-123")))["spec"]  # who may see Explore may ask
    finally:
        for f in (folder / "products").iterdir():
            f.unlink()


def test_what_a_metric_reads_through_a_filter_is_outside_too():
    from app import products

    m = {"metadata": {"project_name": "shop"},
         "nodes": {f"model.shop.{n}": {"resource_type": "model", "package_name": "shop", "name": n, "schema": "main", "alias": n} for n in ("orders", "customers", "spine")},
         "semantic_models": {f"semantic_model.shop.{n}": {"name": n, "depends_on": {"nodes": [f"model.shop.{n}"]}} for n in ("orders", "customers")}}
    sql = "select 1 from main.orders o join main.customers c on true join main.spine s on true"
    assert products.read_outside(m, sql, "duckdb", {"model.shop.orders"}) == ["customers"]
    assert products.read_outside(m, sql, "duckdb", {"model.shop.orders", "model.shop.customers"}) == []


def test_a_product_is_drafted_from_models_that_exist(client, shop, provider, tmp_path):  # noqa: F811
    on(client, provider)
    folder = tmp_path / "shop"
    names = [n["name"] for n in manifest()["nodes"].values() if n["resource_type"] == "model" and n["package_name"] == "shop"]
    _product(folder, "customers", [names[1]], domain="crm")

    def ask(*answers, **body):
        provider.answers = [json.dumps(a) for a in answers]
        return client.post(f"/api/projects/{shop}/ai/product", headers=H, json=body)

    good = {"title": "Customers", "name": "customers", "description": "One row per customer.", "domain": "crm",
            "audience": "Support", "questions": ["Who buys most?", 7, " "], "limits": None, "models": [{"name": names[0].upper(), "why": "The main table"}], "owner": "someone", "status": "active"}
    got = last(ask({**good, "models": [{"name": "made_up"}]}, good, about="who our customers are"))
    assert got == {"type": "done", "title": "Customers", "name": "customers_2", "description": "One row per customer.", "domain": "crm",
                   "audience": "Support", "questions": ["Who buys most?"], "limits": "", "models": [{"name": names[0], "why": "The main table"}]}  # no owner and no status, whatever it says
    assert "made_up" in provider.asked and "who our customers are" in provider.asked
    assert "Already in the product customers" in provider.asked and "Domains in use: crm" in provider.asked
    # its own name stays free while it is edited, and what the person has is passed on
    assert last(ask(good, editing="customers", title="My title", questions=["Who left?"], models=[names[0]]))["name"] == "customers"
    assert "title: My title" in provider.asked and "questions: Who left?" in provider.asked and f"models: {names[0]}" in provider.asked
    assert last(ask({"cannot": "Nothing about the weather."}, about="weather")) == {"type": "done", "cannot": "Nothing about the weather."}
    assert last(ask({**good, "models": []}))["type"] == "error"
    assert [p.name for p in (folder / "products").iterdir()] == ["customers.yml"]  # nothing is saved


def test_drafting_a_product_is_for_developers_and_can_be_off(client, shop, provider):  # noqa: F811
    on(client, provider)
    val = _login(client.app, "val", "password-123")
    assert val.post(f"/api/projects/{shop}/ai/product", headers=H, json={}).status_code == 403
    assert val.get(f"/api/projects/{shop}/ai").json()["features"]["products"] is False
    client.put("/api/ai-settings", headers=H, json={"features": {"products": False}})
    assert client.post(f"/api/projects/{shop}/ai/product", headers=H, json={}).status_code == 403
    assert provider.seen == []
