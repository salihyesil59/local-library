"""Embedding model defaults, query instructions and the guard against mixing vectors of different models."""

import json
import threading
import urllib.request

import pytest

from local_library.servers import common
from local_library.servers.common import DEFAULT_EMBED_MODEL, Embedder, HashEmbedder
from local_library.servers.library.server import Library


class Recorder(HashEmbedder):
    def __init__(self, model):
        super().__init__()
        self.model = model


def test_default_model_and_query_instruction(monkeypatch):
    monkeypatch.delenv("LOCAL_LIBRARY_EMBED_MODEL", raising=False)
    monkeypatch.delenv("LOCAL_LIBRARY_EMBED_QUERY_TASK", raising=False)
    monkeypatch.delenv("LOCAL_LIBRARY_EMBED_BASE_URL", raising=False)
    monkeypatch.setenv("LOCAL_LIBRARY_BASE_URL", "http://localhost:8888/v1")
    monkeypatch.setenv("LOCAL_LIBRARY_API_KEY", "sk-unsloth-test")
    sent, requests = [], []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps({"data": [{"index": 0, "embedding": [1.0, 0.0]}]}).encode()

    def urlopen(req, timeout):
        sent.append(json.loads(req.data))
        requests.append(req)
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    e = Embedder()
    assert e.model == DEFAULT_EMBED_MODEL == "default"
    e.embed(["Kara cisim nedir?"], query=True)
    assert requests[0].full_url == "http://localhost:8888/v1/embeddings"
    assert requests[0].get_header("Authorization") == "Bearer sk-unsloth-test"  # the server's API key goes with it
    e.embed(["A black body absorbs all radiation."])
    assert sent[0]["input"][0].startswith("Instruct: ") and sent[0]["input"][0].endswith("\nQuery: Kara cisim nedir?")
    assert sent[1]["input"] == ["A black body absorbs all radiation."]  # documents get no instruction

    bilge = Embedder(model="Kagan-Bilge-embedding-1B-Q8_0.gguf")
    bilge.embed(["Kara cisim nedir?"], query=True)
    bilge.embed(["Kara cisim bütün ışınımı soğurur."])
    assert sent[2]["input"] == [
        "Yönerge: Bir soru verildiğinde, soruyu yanıtlayan pasajları getirin\nSorgu: Kara cisim nedir?"
    ]
    assert sent[3]["input"] == ["Kara cisim bütün ışınımı soğurur."]

    monkeypatch.setenv("LOCAL_LIBRARY_EMBED_MODEL", "text-embedding-bge-m3")
    assert Embedder().query_task == ""  # other models: no instruction unless configured
    monkeypatch.setenv("LOCAL_LIBRARY_EMBED_QUERY_TASK", "")
    monkeypatch.setenv("LOCAL_LIBRARY_EMBED_MODEL", DEFAULT_EMBED_MODEL)
    assert Embedder().query_task == ""  # empty string turns it off


def test_embeddings_may_come_from_another_server(monkeypatch):
    monkeypatch.setenv("LOCAL_LIBRARY_BASE_URL", "http://localhost:8888/v1")
    monkeypatch.setenv("LOCAL_LIBRARY_EMBED_BASE_URL", "http://localhost:8081/v1/")
    monkeypatch.delenv("LOCAL_LIBRARY_API_KEY", raising=False)
    e = common.make_embedder()
    assert e.base_url == "http://localhost:8081/v1" and e.api_key == "" and e.available
    assert not common.make_embedder({"LOCAL_LIBRARY_EMBED_BACKEND": "none"}).available
    assert common.make_embedder({"LOCAL_LIBRARY_EMBED_BACKEND": "lmstudio"}).available  # the name of earlier versions


def test_library_model_change_disables_dense_until_reembed(tmp_path):
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "a.md").write_text("Black-body radiation follows Planck's law.", encoding="utf-8")
    db = tmp_path / "lib.sqlite"
    Library(db, zim_paths=[], embedder=Recorder("model-a")).index_folder(str(papers))

    lib = Library(db, zim_paths=[], embedder=Recorder("model-b"))
    assert lib.stale_model == "model-a" and lib.status()["stale_vectors_from"] == "model-a"
    assert lib.search("Planck law")[0]["title"]  # keyword search still works
    assert lib.reembed() == 1
    assert Library(db, zim_paths=[], embedder=Recorder("model-b")).stale_model is None


def make_library(tmp_path, files: dict[str, str], **options) -> Library:
    papers = tmp_path / "papers"
    papers.mkdir()
    for name, text in files.items():
        (papers / name).write_text(text, encoding="utf-8")
    options.setdefault("embedder", Recorder("model-a"))
    library = Library(tmp_path / "lib.sqlite", zim_paths=[], **options)
    library.index_folder(str(papers))
    return library


def recorded_model(library) -> str:
    return library.conn.execute("SELECT value FROM meta WHERE key = 'embedding_model'").fetchone()[0]


def test_a_library_without_vectors_takes_the_new_model(tmp_path):
    make_library(tmp_path, {"a.md": "Planck's law."}, embed_on_index=False)
    app = Library(tmp_path / "lib.sqlite", zim_paths=[], embedder=Recorder("model-b"), embed_on_index=False)
    assert app.stale_model is None and recorded_model(app) == "model-b"

    # opened by a program with another model before the first vector is stored: the vectors' own model is recorded
    other = Library(tmp_path / "lib.sqlite", zim_paths=[], embedder=Recorder("model-a"), embed_on_index=False)
    assert app.embed_missing() == 1 and recorded_model(app) == "model-b"
    assert other.search("Planck", sources="text")[0]["score"] is None  # vectors of another model are not compared
    (tmp_path / "papers" / "b.md").write_text("Noether's theorem.", encoding="utf-8")
    other.index_folder(str(tmp_path / "papers"))
    assert other.embed_missing() == 0 and other.stale_model == "model-b"  # nor stored next to each other


def test_text_is_indexed_and_searched_without_waiting_for_embeddings(tmp_path, monkeypatch):
    embedder = Recorder("model-a")
    documents = []
    embed = embedder.embed
    embedder.embed = lambda texts, query=False: (None if query else documents.extend(texts)) or embed(texts)
    files = {f"{n}.md": f"Passage {n} about the Planck constant." for n in range(5)}
    library = make_library(tmp_path, files, embedder=embedder, embed_on_index=False)
    monkeypatch.setenv("LOCAL_LIBRARY_DIR", str(tmp_path / "papers"))
    (tmp_path / "papers" / "new.md").write_text("Noether's theorem.", encoding="utf-8")
    hit = library.search("Noether")[0]  # the search indexes the new file, as text
    assert hit["title"] == "new" and hit["score"] is None and documents == []

    reports = []
    assert library.embed_missing(batch=2, progress=lambda *p: reports.append(p), stop=lambda: len(reports) == 2) == 4
    assert reports == [(2, 6), (4, 6)]
    assert library.embed_missing(batch=2, progress=lambda *p: reports.append(p)) == 2 and reports[-1] == (2, 2)
    assert len(documents) == 6 and library.search("Noether")[0]["score"] > 0.5


def test_embedding_in_a_thread_while_files_are_searched_and_indexed_again(tmp_path):
    library = make_library(
        tmp_path, {f"{n}.md": f"Planck passage number {n}." for n in range(40)}, embed_on_index=False
    )
    papers = tmp_path / "papers"
    sent, changed, errors = threading.Event(), threading.Event(), []
    embed = library.embedder.embed

    def slow(texts, query=False):
        if threading.current_thread() is not threading.main_thread() and not sent.is_set():
            sent.set()
            changed.wait(10)  # the files change while the first batch is at the embedding server
        return embed(texts, query)

    library.embedder.embed = slow

    def work():
        try:
            library.embed_missing(batch=4)
        except Exception as e:
            errors.append(e)

    thread = threading.Thread(target=work)
    thread.start()
    assert sent.wait(10)
    for n in range(40):
        (papers / f"{n}.md").write_text(f"Noether theorem, version two of {n}.", encoding="utf-8")
    library.index_folder(str(papers))
    changed.set()
    while thread.is_alive():
        assert library.search("Noether theorem", sources="text")
    thread.join()
    assert not errors
    library.embed_missing()
    for row in library.conn.execute("SELECT text, embedding FROM chunks"):  # no chunk got the vector of an old text
        assert row["embedding"] == common.to_blob(embed([row["text"]])[0])


def test_scores_are_cosines_and_the_vectors_stay_in_memory(tmp_path, monkeypatch):
    files = {"a.md": "planck law", "b.md": "planck constant value", "c.md": "noether theorem"}
    library = make_library(tmp_path, files)
    read = []
    original = library._vectors._read
    monkeypatch.setattr(library._vectors, "_read", lambda ids: (read.append(len(ids)), original(ids))[1])

    def search(query, **options):
        return {h["title"]: h["score"] for h in library.search(query, sources="text", **options)}

    scores = search("planck law")
    assert scores["a"] == pytest.approx(1, abs=1e-3) and scores["b"] == pytest.approx(1 / 6**0.5, abs=1e-3)
    assert search("planck law", english_query="planck law")["a"] == pytest.approx(1, abs=1e-3)
    assert read == [3]  # once for both searches

    papers = tmp_path / "papers"
    (papers / "c.md").write_text("planck law", encoding="utf-8")
    (papers / "b.md").unlink()
    library.index_folder(str(papers))
    scores = search("planck law")
    assert set(scores) == {"a", "c"} and scores["c"] == pytest.approx(1, abs=1e-3)
    assert read == [3, 1]  # only the changed file's vector

    library.embedder.dim = 64  # the same chunks get other vectors
    library.reembed()
    assert search("planck law")["a"] == pytest.approx(1, abs=1e-3) and read == [3, 1, 2]

    library.embedder.embed = lambda texts, query=False: None  # the embedding server is gone
    assert search("planck law") == {"a": None, "c": None}
