# MCP server

The `library` server is a stdio MCP server installed as the command `local-library-mcp`, in `.venv\Scripts\` on
Windows and `.venv/bin/` on Linux. It is for MCP clients without a shell; an agent with a bash tool can use the
command line and its skills instead. It reads the `LOCAL_LIBRARY_*` variables listed in the [README](../README.md#configuration). The `library` tools
are also on the command line (`local-library search`, `read`, `wiki`, `docs`; see the README). Each job is done by exactly one tool:

| Job | Tool |
|---|---|
| find passages in your library (and offline arXiv abstracts, ZIM archives) | `library` → `search_library` |
| read pages or a passage in context | `library` → `read_library` |
| a Wikipedia article or section | `library` → `wikipedia` |
| programming documentation | `library` → `docs` |
| arXiv online | `library` → `search_arxiv`, `read_arxiv` |

## library

[`src/local_library/servers/library`](../src/local_library/servers/library): everything the model can look up.

| Tool | Purpose |
|---|---|
| `search_library` | passages from your library (`LOCAL_LIBRARY_DIR`: PDF / .docx / .md / .txt, subfolders included, plus Zotero / BibTeX items) and offline arXiv abstracts; `sources=zim` also searches inside the offline Wikipedia and documentation archives. Any language, plus an optional `english_query`. `scope` limits it to folders of the library (comma separated). Hits show a chunk id, page and source, and authors / year / DOI / citekey when known |
| `read_library` | a hit with the passages around it (chunk id), or pages of a library file (`source` as a hit shows it); a reply that does not reach the end says what to read next (`[Read on: chunk M]`, `[Read on: page=P of T]`) |
| `wikipedia` | Wikipedia article in any language (`lang`: en, tr, de, ...) from the `wikipedia_*` ZIM archives (TeX formulas kept); online as fallback, `online=True` skips the archive for very recent topics |
| `docs` | offline programming documentation from the `devdocs_*` ZIM archives (Python, numpy, pandas, matplotlib, ...); code blocks keep their indentation |
| `search_arxiv` / `read_arxiv` | arXiv API search (`newest_first` for recent work) and PDF page reading; needs internet, PDFs are cached in `<library>\.local-library\cache\arxiv` |
| `read_pdf` | pages of any PDF file on this computer by its absolute path (a paper that is not in the library); `query` finds the pages that contain a term |

**Indexing.** `LOCAL_LIBRARY_DIR` is indexed automatically: a search first picks up new and changed files
(checked at most every 30 seconds; a large first index is spread over several searches, up to ~20 s each).
`local-library index` indexes it in one go, a few minutes for 200 books. Scanned PDFs have no text and need OCR first.
PDFs are read with pypdfium2; of Word documents (.docx) the paragraphs and tables are indexed, a table row as one
line, and `read_library` shows them in parts like a text file.
`local-library index` and `--status` list the PDFs without text. Running heads and footers that repeat on a PDF's
pages are left out of the index and of the pages `read_library` shows (the first one stays);
`local-library index --force` applies this to files indexed by an older version.
Other collections are added from the shell:

```powershell
local-library index                              # LOCAL_LIBRARY_DIR now
local-library index $HOME\papers                 # another folder
local-library index --zotero $HOME\Zotero        # Zotero library: PDFs + authors, year, DOI
local-library index --bib refs.bib               # BibTeX (linked PDFs in full, others by abstract)
local-library index --arxiv $HOME\local-library\.local-library\arxiv\metadata.jsonl --categories hep-th,quant-ph --since 2018-01-01
local-library index --status
```

On Linux the paths are `~/papers`, `~/Zotero`, ... The indexer runs in your shell, so set the `LOCAL_LIBRARY_*`
variables in the shell too if you changed them in `mcp.json` (the Terminal shortcut does this).

**Ranking.** Keyword search (SQLite FTS5 / BM25, English word stems: `operators` also finds `operator`) always
runs, as several rankings: passages with any of the words, with the words side by side (`"harmonic oscillator"`),
and with all topic words of the query or of `english_query`. A Turkish query (Turkish letters, function words such
as `nedir`, or endings such as `-nin`, `-larin`, also typed without Turkish letters) adds the any-word and all-words
rankings with each word longer than six letters cut to its first six as a prefix (`"anayas"*` finds `anayasanın`,
`anayasada`), since the porter stemmer knows only English endings. The index drops the marks of ç ğ ö ş ü and
stores ı as i, so `isik` finds `ışık`.
With an embedding model, semantic ranking is added;
all are merged with reciprocal-rank fusion; optional cross-encoder re-ranking with `LOCAL_LIBRARY_RERANK_MODEL`
(e.g. `BAAI/bge-reranker-v2-m3`, extra `[rerank]`). Tables of contents and index pages come after the passages,
and one file has at most three hits in a row, so the hits come from several books. A database from an older
version gets its keyword index rebuilt once, on the first search (a few seconds). The example configs set `LOCAL_LIBRARY_EMBED_BACKEND=none`:
next to a 35B model an embedding model costs speed, and the model bridges languages itself through
`english_query`.

**ZIM archives** are too big to index fully. A search with `sources=zim` uses each archive's own full-text index
to fetch candidate articles, splits them into sections and caches those in the index.

**Sections.** `wikipedia` and `docs` cut pages at ~12,000 characters and take a `section` argument:

- Section markers are the page headings, plus every API entry in the docs (e.g. `pathlib.Path.glob`).
- `section` matches exactly, as a suffix (`glob`, `Path.glob`) or as a substring, and returns only that part.
- A truncated page ends with its section list, so the model can ask for the right part.
- `docs` jumps on its own when the query names an entry on a long page: `docs("pathlib.Path.glob")` returns that
  ~2,000-character entry instead of the first 12,000 characters of the 127,000-character `pathlib` page.
- An API entry keeps its own Notes / Examples and ends at the next entry.

In small archives (DevDocs) entries are also matched by path, because DevDocs titles a page after its last entry:
C's `printf` family is a page titled `sprintf_s`. DevDocs has no scipy or sympy, so read their docstrings with
`help()` in `python`.

**Where the data lives.** Everything is in SQLite files in the library's hidden folder `.local-library`; there
is no separate vector
database:

- `library.sqlite` has a `docs` table (files, ZIM articles, references) and a `chunks` table: each chunk's text,
  page and, with embeddings, its vector (float16, 2 KB per chunk for Qwen3-Embedding-0.6B). `chunks_fts` is the
  BM25 index.
- A running server reads the vectors into memory on the first semantic search (the size they have in the
  database: 370 MB for 90,000 chunks of 2048 dimensions) and after that only new ones.

**Changing the embedding model.** Vectors of different models are not comparable. Each database records the
model that produced its vectors (`meta` table). After a model change, semantic ranking turns off and keyword
search keeps working until `local-library index --reembed` embeds the library again. A database without any
vector takes the new model at once. Qwen3-Embedding expects a task instruction before queries; the servers add
one automatically for it and for the server's `default` embedding model (`LOCAL_LIBRARY_EMBED_QUERY_TASK`, empty
turns it off). Models with `bilge-embedding` in their name get theirs in Turkish (`Yönerge: ...`, `Sorgu: ...`).

**Where the embeddings come from.** `POST /embeddings` of `LOCAL_LIBRARY_EMBED_BASE_URL`, else `LOCAL_LIBRARY_BASE_URL`,
with `LOCAL_LIBRARY_API_KEY` as the bearer token, for the model `LOCAL_LIBRARY_EMBED_MODEL` (default `default`, the embedding
model Unsloth Studio is set up with).

## From Python

A program can use the library in its own process and make the embeddings in the background:

```python
from local_library.servers.common import Embedder
from local_library.servers.library.server import Library

embedder = Embedder("http://127.0.0.1:8081/v1", "Kagan-Bilge-embedding-1B", api_key="...")
lib = Library(embedder=embedder, embed_on_index=False)  # indexing and searching only store text
lib.index_folder(folder, progress=lambda done, total, name: ...)
lib.embed_missing(progress=lambda done, total: ..., stop=event.is_set)  # may run in another thread
hits = lib.search("Kara cisim nedir?")  # each hit has a score: cosine similarity, or None without a vector
```

- `embed_missing` has its own database connection and may run while the same `Library` searches and indexes.
  Everything else of one `Library` is for one thread at a time; a second thread can open its own.
- `embed_missing` returns the number of chunks it embedded. After `stop`, the next call goes on from there.
- When a request to the embedding server fails, `embedder.available` turns False and search goes on by keyword;
  set it to True to try the server again.
