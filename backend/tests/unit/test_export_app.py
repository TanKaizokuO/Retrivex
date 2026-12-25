"""The exported app itself, run as its own process with `retrivex` blocked: what it does with bad
files, two ingests at once, a damaged index, unknown callers and a slow search.

covers: F-EXP-02, F-EXP-04
"""

import http.server
import io
import json
import os
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import pytest

from retrivex.export.generator import flatten, generate
from retrivex.pipeline.build import linear_graph

HASH = "retrivex-hash-384"


def project(root: Path, **configs: Any) -> Path:
    configs.setdefault("reranker", False)
    for path, content in generate(flatten(linear_graph(**configs), HASH)).items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


@pytest.fixture(scope="module")
def default_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return project(tmp_path_factory.mktemp("exported"))


# What every script below starts with. `call` is the app as a server calls it: it also says how
# many pieces of the body the app asked for.
PRELUDE = r"""
import asyncio, contextlib, json, os, subprocess, sys, threading, time, uuid
from pathlib import Path
sys.modules["retrivex"] = None
sys.path.insert(0, ".")
import app, providers, store
from typer.testing import CliRunner

TMP = Path(os.environ["TMP_DIR"])
LOCAL = ("Host", "localhost:8000")
JSON = ("Content-Type", "application/json")
QUESTION = json.dumps({"question": "How long are backups kept?"}).encode()


async def call(method, path, headers=(LOCAL,), body=b"", chunked=False, root_path=""):
    pieces = [body[i : i + 16384] for i in range(0, len(body), 16384)] or [b""]
    raw = [(k.lower().encode(), v.encode()) for k, v in headers]
    if not chunked:
        raw.append((b"content-length", str(len(body)).encode()))
    reads, sent = 0, []

    async def receive():
        nonlocal reads
        if reads == len(pieces):
            return {"type": "http.disconnect"}
        reads += 1
        return {"type": "http.request", "body": pieces[reads - 1], "more_body": reads < len(pieces)}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": root_path, "headers": raw,
        "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
    }
    await app.api(scope, receive, send)
    reply = b"".join(m.get("body", b"") for m in sent[1:]).decode()
    return sent[0]["status"], reply, reads


def upload(*files, headers=(LOCAL,)):
    part = '--B\r\nContent-Disposition: form-data; name="file"; filename="{}"\r\n\r\n{}\r\n'
    body = "".join(part.format(name, text) for name, text in files) + "--B--\r\n"
    kind = ("Content-Type", "multipart/form-data; boundary=B")
    return call("POST", "/ingest", [*headers, kind], body.encode())


def stored():
    index = app.load_index()
    return {d["name"]: d["text"] for d in index.documents.values()}


def cli(*args):
    result = CliRunner().invoke(app.cli, list(args))
    return [result.exit_code, result.output]


def out(value):
    print("RESULT " + json.dumps(value))
"""


def run(folder: Path, tmp: Path, script: str, **env: str) -> Any:
    """`script` in the exported project; returns what it passed to `out`."""
    done = subprocess.run(
        [sys.executable, "-c", PRELUDE + script],
        cwd=folder,
        env={
            "PATH": os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
            "RAG_INDEX_DIR": str(tmp / "index"),
            "TMP_DIR": str(tmp),
            **env,
        },
        capture_output=True,
        text=True,
        timeout=90,
    )
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    assert done.returncode == 0 and lines, done.stdout[-2000:] + done.stderr[-4000:]
    return json.loads(lines[-1].removeprefix("RESULT "))


def documents(tmp: Path, name: str = "documents", **files: str) -> Path:
    folder = tmp / name
    folder.mkdir()
    for stem, text in files.items():
        (folder / f"{stem}.txt").write_text(text, encoding="utf-8")
    return folder


# --- ingest -------------------------------------------------------------------------------------


def test_a_file_that_fails_does_not_end_the_run(default_project: Path, tmp_path: Path) -> None:
    folder = documents(
        tmp_path,
        a="Backups are kept for thirty five days.",
        c="The port is 8000.",
        short="wrong-size vector",
        nan="not-a-number vector",
    )
    (folder / "b.pdf").write_bytes(b"%PDF-1.4 damaged")
    latin1 = os.path.join(os.fsencode(folder), b"r\xe9sum\xe9.txt")
    with open(latin1, "wb") as handle:
        handle.write(b"Some other text.")
    os.symlink("a.txt", os.path.join(os.fsencode(folder), b"l\xefnk.txt"))
    locked = folder / "locked"  # listed, but nothing in it can be looked at
    locked.mkdir()
    (locked / "d.txt").write_text("unreachable")
    locked.chmod(0o400)

    result = run(
        default_project,
        tmp_path,
        """
real_extract = app.extract_file
def extract(path, file_type, name):
    if name == "b.pdf":
        raise IndexError("SECRET words of the document")
    return real_extract(path, file_type, name)
app.extract_file = extract

embedder = providers.get_embedder()
real_embed = embedder.embed_documents
async def embed(texts):
    if "wrong-size" in texts[0]:
        return [[1.0, 2.0]]
    if "not-a-number" in texts[0]:
        return [[float("nan")] * 384]
    return await real_embed(texts)
embedder.embed_documents = embed

code, output = cli("ingest", str(TMP / "documents"))
out({"code": code, "output": output, "names": sorted(stored())})
""",
    )
    locked.chmod(0o700)
    assert result["code"] == 0, result["output"]
    output = result["output"]
    assert result["names"] == ["a.txt", "c.txt", "r\\xe9sum\\xe9.txt"], output
    assert "failed b.pdf: IndexError" in output
    assert "failed short.txt: ValueError" in output
    assert "failed nan.txt: ValueError" in output
    assert "skipped l\\xefnk.txt: a symbolic link" in output
    assert os.getuid() == 0 or "skipped locked/d.txt: cannot be read" in output
    assert "SECRET" not in output


def test_a_run_cut_short_keeps_what_it_did(default_project: Path, tmp_path: Path) -> None:
    documents(tmp_path, a="Backups are kept for thirty five days.", b="interrupt here", c="x y z")
    names = run(
        default_project,
        tmp_path,
        """
embedder = providers.get_embedder()
real_embed = embedder.embed_documents
async def embed(texts):
    if "interrupt" in texts[0]:
        raise KeyboardInterrupt
    return await real_embed(texts)
embedder.embed_documents = embed

files, _ = app.find_files(TMP / "documents")
with contextlib.suppress(KeyboardInterrupt):
    asyncio.run(app.ingest_files(files))
out(sorted(stored()))
""",
    )
    assert names == ["a.txt"]


def test_one_name_twice_in_a_request(default_project: Path, tmp_path: Path) -> None:
    status, report, names = run(
        default_project,
        tmp_path,
        """
files = [("dir1/report.txt", "alpha backups"), ("dir2/report.txt", "beta restore")]
status, reply, _ = asyncio.run(upload(*files, headers=(LOCAL, ("X-API-Key", "k"))))
out([status, json.loads(reply), stored()])
""",
        APP_API_KEY="k",
    )
    assert status == 200
    assert [e["name"] for e in report["ingested"]] == ["report.txt"]
    [skipped] = report["skipped"]
    assert skipped["name"] == "report.txt" and "same name" in skipped["reason"]
    assert names == {"report.txt": "alpha backups"}


def test_one_ingest_at_a_time(default_project: Path, tmp_path: Path) -> None:
    documents(tmp_path, fromcli="Zebra note written by the command line.")
    result = run(
        default_project,
        tmp_path,
        """
entered, gate = threading.Event(), threading.Event()
real_process = app.process
async def process(name, path):
    if name == "first.txt":
        entered.set()
        await asyncio.to_thread(gate.wait, 30)
    return await real_process(name, path)
app.process = process

async def main():
    key = (LOCAL, ("X-API-Key", "k"))
    first = asyncio.create_task(upload(("first.txt", "first upload"), headers=key))
    await asyncio.to_thread(entered.wait, 30)
    command = [sys.executable, "app.py", "ingest", str(TMP / "documents")]
    other = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True)
    second = asyncio.create_task(upload(("second.txt", "second upload"), headers=key))
    done, _ = await asyncio.wait({second}, timeout=10)
    gate.set()
    return {
        "cli": [other.returncode, other.stderr],
        "second": (await second)[:2] if done else "waited for the first",
        "first": (await first)[0],
        "after": (await upload(("third.txt", "third upload"), headers=key))[0],
        "names": sorted(stored()),
    }

out(asyncio.run(main()))
""",
        APP_API_KEY="k",
    )
    code, error = result["cli"]
    assert code == 1 and "another ingest is running" in error, result
    status, reply = result["second"]
    assert status == 409 and "another ingest is running" in reply
    assert result["first"] == result["after"] == 200
    assert result["names"] == ["first.txt", "third.txt"]


# --- the index ----------------------------------------------------------------------------------


def test_an_index_built_with_other_settings_is_kept(tmp_path: Path) -> None:
    folder = project(tmp_path / "project")
    documents(tmp_path, a="Backups are kept for thirty five days.")
    documents(tmp_path, "more", b="The port is 8000.")
    run(folder, tmp_path, 'out(cli("ingest", str(TMP / "documents")))')
    before = (tmp_path / "index" / "index.npz").read_bytes()
    config = json.loads((folder / "pipeline.json").read_text())
    config["chunker"]["chunk_size"] -= 1
    (folder / "pipeline.json").write_text(json.dumps(config))

    result = run(
        folder,
        tmp_path,
        """
status, reply, _ = asyncio.run(upload(("c.txt", "text"), headers=(LOCAL, ("X-API-Key", "k"))))
out({
    "ingest": cli("ingest", str(TMP / "more")),
    "query": cli("query", "backups"),
    "http": [status, reply],
})
""",
        APP_API_KEY="k",
    )
    for code, output in (result["ingest"], result["query"]):
        assert code == 1 and "other chunking or embedding settings" in output, result
        assert "delete index.npz" in output and str(tmp_path / "index") in output
    status, reply = result["http"]
    assert status == 409 and "delete index.npz" in reply and str(tmp_path) not in reply
    assert (tmp_path / "index" / "index.npz").read_bytes() == before


def damaged(data: bytes) -> dict[str, bytes]:
    """Files that are not the index they were, from the good one `data`."""
    with np.load(io.BytesIO(data)) as good:
        vectors = good["vectors"]
        records = json.loads(good["records"].tobytes())

    def pack(vectors: np.ndarray, records: Any) -> bytes:
        out = io.BytesIO()
        raw = np.frombuffer(json.dumps(records).encode(), dtype=np.uint8)
        np.savez(out, vectors=vectors, records=raw)
        return out.getvalue()

    npy = io.BytesIO()
    np.save(npy, np.zeros(3))
    chunk = records["chunks"][0]
    no_text = {name: value for name, value in chunk.items() if name != "text"}
    strange = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(strange, "w") as target:
        for name in source.namelist():
            target.writestr(name, source.read(name))
    packed = bytearray(strange.getvalue())
    packed[packed.index(b"PK\x01\x02") + 10] = 99  # a compression method nothing knows
    return {
        "empty": b"",
        "garbage": b"hello world",
        "npy": npy.getvalue(),
        "compression": bytes(packed),
        "records-list": pack(vectors, [1]),
        "chunks-number": pack(vectors, {**records, "chunks": 5}),
        "no-text": pack(vectors, {**records, "chunks": [no_text]}),
        "extra-field": pack(vectors, {**records, "chunks": [{**chunk, "more": 1}]}),
        "text-number": pack(vectors, {**records, "chunks": [{**chunk, "text": 5}]}),
        "no-document": pack(vectors, {**records, "documents": {}}),
        "int-vectors": pack((vectors * 100).astype(int), records),
        "float64-vectors": pack(vectors.astype(np.float64), records),
        "nan-vectors": pack(vectors * np.nan, records),
        "short-vectors": pack(vectors[:, :10], records),
    }


def test_a_damaged_index_says_what_to_do(default_project: Path, tmp_path: Path) -> None:
    documents(tmp_path, a="Backups are kept for thirty five days.")
    run(default_project, tmp_path, 'out(cli("ingest", str(TMP / "documents")))')
    cases = damaged((tmp_path / "index" / "index.npz").read_bytes())
    for name, data in cases.items():
        (tmp_path / "cases" / name).mkdir(parents=True)
        (tmp_path / "cases" / name / "index.npz").write_bytes(data)

    results = run(
        default_project,
        tmp_path,
        """
results = {}
for folder in sorted((TMP / "cases").iterdir()):
    os.environ["RAG_INDEX_DIR"] = str(folder)
    try:
        status, reply, _ = asyncio.run(call("POST", "/query", (LOCAL, JSON), QUESTION))
    except Exception as exc:
        status, reply = 500, type(exc).__name__
    results[folder.name] = [cli("query", "backups"), cli("ingest", str(TMP / "documents")),
                            status, reply]
out(results)
""",
    )
    assert set(results) == set(cases)
    for name, (query, ingest, status, reply) in results.items():
        for code, output in (query, ingest):
            assert code == 1 and "delete index.npz and ingest again" in output, (name, output)
        assert status == 409 and "delete index.npz" in reply, (name, status, reply)
        assert str(tmp_path) not in reply, name
        assert (tmp_path / "cases" / name / "index.npz").read_bytes() == cases[name], name


def test_the_index_is_read_once_until_it_changes(default_project: Path, tmp_path: Path) -> None:
    result = run(
        default_project,
        tmp_path,
        """
loads = []
real_load = store.load
def load(key, dim):
    loads.append(threading.current_thread() is threading.main_thread())
    return real_load(key, dim)
store.load = load
key = (LOCAL, ("X-API-Key", "k"))

async def ask():
    status, reply, _ = await call("POST", "/query", [*key, JSON], QUESTION)
    return sorted(s["document"] for s in json.loads(reply)["sources"])

async def main():
    await upload(("a.txt", "Backups are kept for thirty five days."), headers=key)
    loads.clear()
    first = await asyncio.gather(*[ask() for _ in range(4)])
    before = len(loads)
    await upload(("b.txt", "Backups are kept on tape."), headers=key)
    loads.clear()
    second = [await ask(), await ask()]
    return {"first": first, "loads": before, "second": second, "again": len(loads),
            "on_the_server_loop": loads}

out(asyncio.run(main()))
""",
        APP_API_KEY="k",
    )
    assert result["first"] == [["a.txt"]] * 4
    assert result["loads"] == 1
    assert result["second"] == [["a.txt", "b.txt"]] * 2
    assert result["again"] == 1
    assert result["on_the_server_loop"] == [False]


@pytest.mark.parametrize("slow", ["load", "search", "save", "embed"])
def test_slow_work_does_not_stop_the_server(
    default_project: Path, tmp_path: Path, slow: str
) -> None:
    result = run(
        default_project,
        tmp_path,
        """
SLOW = os.environ["SLOW"]
key = (LOCAL, ("X-API-Key", "k"))

def blocking(real):
    def wrapper(*args, **kwargs):
        time.sleep(1.5)
        return real(*args, **kwargs)
    return wrapper

async def main():
    await upload(("a.txt", "Backups are kept for thirty five days."), headers=key)
    if SLOW == "load":
        store.load = blocking(store.load)
    if SLOW == "save":
        store.save = blocking(store.save)
    if SLOW == "search":
        real = app.MemorySearchBackend.vector_search
        async def vector_search(*args, **kwargs):
            time.sleep(1.5)
            return await real(*args, **kwargs)
        app.MemorySearchBackend.vector_search = vector_search
    if SLOW == "embed":
        embedder = providers.get_embedder()
        real_embed = embedder.embed_documents
        async def embed(texts):
            time.sleep(1.5)
            return await real_embed(texts)
        embedder.embed_documents = embed
    if SLOW in ("save", "embed"):
        work = asyncio.create_task(upload(("b.txt", "tape"), headers=key))
    else:
        work = asyncio.create_task(call("POST", "/query", [*key, JSON], QUESTION))
    await asyncio.sleep(0.5)
    health = (await call("GET", "/health"))[0]
    return {"health": health, "still_working": not work.done(), "work": (await work)[0]}

out(asyncio.run(main()))
""",
        APP_API_KEY="k",
        SLOW=slow,
    )
    assert result == {"health": 200, "still_working": True, "work": 200}


def test_the_offline_embedder_lets_other_threads_run(default_project: Path, tmp_path: Path) -> None:
    """A thread is not enough for it: its many tiny numpy calls keep the interpreter lock."""
    waiting = run(
        default_project,
        tmp_path,
        """
words = " ".join(f"word{i}" for i in range(70))
texts = [f"{i} {words}" for i in range(24_000)]
embed = providers.get_embedder().embed_documents
worker = threading.Thread(target=lambda: asyncio.run(embed(texts)))
start = last = time.perf_counter()
worker.start()
waits = []
while worker.is_alive():
    time.sleep(0.002)
    now = time.perf_counter()
    waits.append(now - last)
    last = now
out(sum(wait for wait in waits if wait > 0.05) / (now - start))
""",
    )
    assert waiting < 0.5  # the share of the run another thread spent kept waiting


# --- who may ask --------------------------------------------------------------------------------


def test_without_a_key_only_loopback_names_are_answered(
    default_project: Path, tmp_path: Path
) -> None:
    result = run(
        default_project,
        tmp_path,
        """
import uvicorn
documents = TMP / "documents"
documents.mkdir()
(documents / "a.txt").write_text("Backups are kept for thirty five days.")
cli("ingest", str(documents))
HOSTS = {
    "localhost": "localhost", "upper": "LocalHost:80", "v4": "127.0.0.1:8000", "v6": "[::1]:1234",
    "bare-v6": "[::1]", "foreign": "evil.example:8000", "suffix": "localhost.evil.example",
    "prefix": "evil.localhost", "user": "evil@localhost", "bare": "::1", "empty": "",
    "port": "localhost:x", "other-v4": "127.0.0.2", "lan": "192.168.1.5:8000",
}

async def main():
    query = {}
    for name, host in HOSTS.items():
        query[name] = (await call("POST", "/query", [("Host", host), JSON], QUESTION))[0]
    query["missing"] = (await call("POST", "/query", [JSON], QUESTION))[0]
    query["twice"] = (await call("POST", "/query", [LOCAL, ("Host", "evil"), JSON], QUESTION))[0]
    evil = ("Host", "evil.example")
    routes = {}
    for path in ("/health", "/docs", "/openapi.json", "/nothing"):
        routes[path] = (await call("GET", path, [evil]))[0]
    refused = (await upload(("b.txt", "x"), headers=(evil,)))[1:]
    os.environ["APP_API_KEY"] = "k"
    keyed = [(await call("POST", "/query", [evil, ("X-API-Key", "k"), JSON], QUESTION))[0],
             (await call("POST", "/query", [evil, JSON], QUESTION))[0]]
    del os.environ["APP_API_KEY"]
    return {"query": query, "routes": routes, "refused": refused, "keyed": keyed}

result = asyncio.run(main())
uvicorn.run = lambda *args, **kwargs: None
result["serve"] = cli("serve")[1]
out(result)
""",
    )
    allowed = {"localhost", "upper", "v4", "v6", "bare-v6"}
    assert result["query"] == {name: 200 if name in allowed else 403 for name in result["query"]}, (
        result["query"]
    )
    assert result["routes"] == {"/health": 200, "/docs": 403, "/openapi.json": 403, "/nothing": 403}
    reply, reads = result["refused"]
    assert "set APP_API_KEY to use another host name" in reply and reads == 0
    assert result["keyed"] == [200, 401]
    assert "localhost" in result["serve"]


def test_refused_before_the_body_is_read(default_project: Path, tmp_path: Path) -> None:
    result = run(
        default_project,
        tmp_path,
        """
right = (LOCAL, ("X-API-Key", "schlüssel"), JSON)
big = b'{"question": "' + b"a" * 100_000 + b'"}'

async def main():
    result = {
        "no_key": await call("POST", "/query", (LOCAL, JSON), b'{"question": [0'),
        "wrong_key": await call("POST", "/query", (LOCAL, ("X-API-Key", "no"), JSON), QUESTION),
        "ingest": await upload(("a.txt", "x"), headers=(LOCAL, ("X-API-Key", "no"))),
        "declared": await call("POST", "/query", right, big),
        "chunked": await call("POST", "/query", right, big, chunked=True),
    }
    invalid = [
        {"question": "SECRET" * 1000},
        {"question": "q", "SECRET": "SECRET"},
        {"question": "q", "top_k": "SECRET"},
        ["SECRET"],
    ]
    result["invalid"] = [await call("POST", "/query", right, json.dumps(b).encode())
                         for b in invalid]
    result["not_json"] = await call("POST", "/query", right, b'{"question": SECRET')
    del os.environ["APP_API_KEY"]
    result["off"] = await upload(("a.txt", "x"))
    return result

out(asyncio.run(main()))
""",
        APP_API_KEY="schlüssel",
    )
    for name, status in (("no_key", 401), ("wrong_key", 401), ("ingest", 401), ("off", 503)):
        assert result[name][0] == status and result[name][2] == 0, (name, result[name])
    assert result["declared"][0] == 413 and result["declared"][2] == 0
    assert result["chunked"][0] == 413 and result["chunked"][2] < 6
    for status, reply, _ in [*result["invalid"], result["not_json"]]:
        assert status == 422 and "SECRET" not in reply and len(reply) < 2000, reply
    assert '"question"' in result["invalid"][0][1]  # it still says where


# --- the language model -------------------------------------------------------------------------


class StubModel(http.server.BaseHTTPRequestHandler):
    """An OpenAI-compatible API on this machine that notes which model it is asked for."""

    asked: ClassVar[list[str]] = []

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.asked.append(body["model"])
        reply = {
            "model": body["model"],
            "choices": [{"message": {"role": "assistant", "content": '{"score": 5}'}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.mark.parametrize(
    ("llm_model", "asked"), [("llama3.2", {"llama3.2"}), ("", {"gpt-4o", "gpt-4o-mini"})]
)
def test_llm_model_wins_for_every_call(tmp_path: Path, llm_model: str, asked: set[str]) -> None:
    folder = project(
        tmp_path / "project",
        generator={"model": "gpt-4o-mini"},
        reranker={"primary": "llm_pointwise", "model": "gpt-4o"},
    )
    documents(tmp_path, a="Backups are kept for thirty five days.")
    StubModel.asked = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, output = run(
            folder,
            tmp_path,
            'cli("ingest", str(TMP / "documents"))\nout(cli("query", "backups"))',
            LLM_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
            LLM_MODEL=llm_model,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert code == 0, output
    assert set(StubModel.asked) == asked


def test_no_way_of_writing_the_path_gets_past_the_key(
    default_project: Path, tmp_path: Path
) -> None:
    """A route also matches its path with a newline after it, or behind a proxy's root path."""
    result = run(
        default_project,
        tmp_path,
        """
async def main():
    form = [LOCAL, ("Content-Type", "multipart/form-data; boundary=B")]
    part = b"--B\\r\\n" b'Content-Disposition: form-data; name="f"; filename="a.txt"'
    part += b"\\r\\n\\r\\nx\\r\\n--B--\\r\\n"
    result = {"off": (await call("POST", "/ingest\\n", form, part))[0]}
    os.environ["APP_API_KEY"] = "k"
    for path, root in (("/query\\n", ""), ("/rag/query", "/rag"), ("/rag/query\\n", "/rag")):
        reply = await call("POST", path, (LOCAL, JSON), QUESTION, root_path=root)
        result[repr(path)] = reply[0]
    result["ingest"] = (await call("POST", "/ingest\\n", form, part))[0]
    result["docs"] = (await call("GET", "/rag/docs", root_path="/rag"))[0]
    return result

out(asyncio.run(main()))
""",
    )
    assert result.pop("off") == 503
    assert result.pop("docs") == 200
    assert set(result.values()) == {401}, result
    assert not (tmp_path / "index" / "index.npz").exists()
