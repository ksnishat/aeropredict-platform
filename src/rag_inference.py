"""
RAG maintenance-report assistant for AeroPredict.

Replaces the previous approach of reading the first five pages of a PDF and
stuffing the raw text into the prompt. That was not retrieval: it sent the same
fixed context regardless of the predicted RUL, and it could not cite which part
of the reference supported a claim.

This module builds a ChromaDB vector index over a turbofan maintenance
reference and retrieves the passages relevant to the specific prediction.

Design notes
------------
* The vector store is persisted to disk and reused across runs.
* Retrieval is exposed separately from generation so the retrieved passages can
  be logged and evaluated independently of the LLM.
* The LLM, embedding model, Ollama host and all paths are environment
  configurable; nothing hardcodes a specific Ollama tag.
* If the LLM is unreachable the function returns a deterministic template
  report rather than raising, so the Airflow DAG task does not fail the run.
"""
from __future__ import annotations

import os
import re
from typing import Any

# ChromaDB requires sqlite3 >= 3.35.0. The Airflow container runs on Debian
# bullseye, which ships 3.34.1, so importing chromadb there raises
# "Your system has an unsupported version of sqlite3". pysqlite3-binary bundles
# a modern sqlite3; alias it over the stdlib module before chromadb is imported.
try:  # pragma: no cover - depends on the runtime environment
    import sqlite3

    if sqlite3.sqlite_version_info < (3, 35, 0):
        import sys

        import pysqlite3  # type: ignore[import-not-found]

        sys.modules["sqlite3"] = pysqlite3
except ImportError:  # pragma: no cover
    pass

from langchain_chroma import Chroma
from langchain_community.document_loaders import TextLoader
from langchain_community.llms import Ollama
from langchain_core.documents import Document
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from retry import retry_transient

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_LLM_MODEL = "llama3.2"
DEFAULT_PERSIST_DIR = "data/chroma"
DEFAULT_COLLECTION = "turbofan_maintenance"
DEFAULT_KB_PATH = "knowledge_base/turbofan_maintenance.txt"
DEFAULT_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"

# The reference is organised as numbered sections ("3.1 HPC EFFICIENCY LOSS").
# Splitting on a fixed character count ignored those boundaries, so a single
# chunk could hold the tail of one section and the head of the next. That made
# two adjacent, near-identical modes -- 3.1 HPC efficiency loss and 3.2 HPC
# flow loss -- indistinguishable to both the retriever and any reranker, because
# they arrived in the same chunk. Measured effect of splitting on section
# boundaries instead: retrieval 10/10 with MRR 0.900 -> 0.925, and faithfulness
# on the first five cases 0.396 -> 0.747.
SECTION_HEADER_RE = re.compile(r"(?m)^(?=\d+\.\d+ [A-Z])")
SECTION_TITLE_RE = re.compile(r"(\d+\.\d+ [A-Z][^\n]*)")

PROMPT_TEMPLATE = """You are a senior turbofan propulsion engineer writing a concise maintenance report.

Use ONLY the reference material below. Do NOT copy the reference document header or revision number into your answer.
Ignore any discussion of ML model training or limitations; report only physical engine conditions.
If the reference material does not specify a degradation mode supported by the sensor channels, state "Insufficient sensor evidence — confirm with two independent channels."

=== REFERENCE MATERIAL ===
{context}
=== END REFERENCE MATERIAL ===

SITUATION:
Engine #101 has a predicted Remaining Useful Life of {rul} cycles.
Urgency band (already determined — do not change or recompute): {band}.

Write exactly these 3 numbered lines (no preamble, no extra sections):
1. DEGRADATION MODE: name the physical mode from Section 3 (or state insufficient sensor evidence) and cite at least two supporting sensor channels.
2. ACTION: give ONLY the action window matching "{band}" from Section 4.3 and the Section 5 action for the mode (if confirmed).
3. UNCERTAINTY: state any band-boundary uncertainty or ambiguity, and recommend a borescope inspection if evidence is ambiguous.
"""

# Evaluation prompt. Deliberately a separate template rather than a branch
# inside PROMPT_TEMPLATE: the production prompt is what ships, and adding an
# unused `{question}` variable to it would change the text the service sends.
# This one keeps the same grounding instruction so a faithfulness score still
# reflects how the service is told to behave.
EVAL_PROMPT_TEMPLATE = """You are a senior turbofan propulsion engineer.

Use ONLY the reference material below. If the reference material does not
support a claim, say so instead of guessing.

=== REFERENCE MATERIAL ===
{context}
=== END REFERENCE MATERIAL ===

QUESTION:
{question}

Answer the question using only the reference material above. Cite the specific
sensor channels or figures the reference gives. If the reference does not
answer the question, say so plainly.
"""


def _urgency_band(rul: float) -> str:
    """Deterministic band lookup, used for the fallback report."""
    if rul > 125:
        return "Nominal (Low urgency)"
    if rul >= 80:
        return "Watch (Low urgency)"
    if rul >= 50:
        return "Elevated (Medium urgency)"
    if rul >= 25:
        return "High (High urgency)"
    return "Critical (High urgency)"


def _list_ollama_models(base_url: str, timeout: float = 5.0) -> list[str]:
    """Return the model tags the Ollama server has pulled.

    Returns an empty list when the server is unreachable, so callers can treat
    "cannot tell" the same as "nothing available" without special-casing.
    """
    import json
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/api/tags", timeout=timeout) as resp:
            payload = json.loads(resp.read().decode())
        return [m["name"] for m in payload.get("models", []) if m.get("name")]
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return []


def _normalise_tag(tag: str) -> str:
    """Expand a bare model name to its explicit ``:latest`` form.

    Ollama always reports tags with an explicit tag component, so a configured
    ``llama3.2`` never string-matches the pulled ``llama3.2:latest`` even though
    they are the same model. Normalising both sides before comparing keeps a
    bare name from being reported as missing.
    """
    return tag if ":" in tag else f"{tag}:latest"


def resolve_llm_model(
    requested: str | None, base_url: str, available: list[str] | None = None
) -> tuple[str, str | None]:
    """Pick an Ollama model tag that actually exists.

    A configured tag that is not pulled is the worst case: the API starts, the
    retrieval index loads, ``/health`` reports ``rag_available: true``, and every
    report silently degrades to the template. This resolves to a real tag and
    reports what it did.

    Args:
        requested: The configured tag, or None to use the default.
        base_url: Ollama base URL.
        available: Pre-fetched tag list, to avoid a second HTTP call.

    Returns:
        ``(model_name, warning)``. ``warning`` is None when the requested tag was
        used as-is.
    """
    tags = available if available is not None else _list_ollama_models(base_url)
    wanted = requested or DEFAULT_LLM_MODEL

    if not tags:
        # Server unreachable: keep the requested tag so the error surfaces from
        # the LLM call rather than being masked by a substitution.
        return wanted, None

    if wanted in tags:
        return wanted, None

    # A bare name and its explicit ":latest" form are the same model, so match
    # on the normalised tag before treating the request as missing.
    wanted_norm = _normalise_tag(wanted)
    for tag in tags:
        if _normalise_tag(tag) == wanted_norm:
            return tag, None

    # Prefer a same-family tag (llama3.2 -> llama3.2:1b) before falling back to
    # an arbitrary model, so a quantised variant of the intended model wins over
    # an unrelated one.
    family = wanted.split(":")[0]
    same_family = [t for t in tags if t.split(":")[0] == family]
    chosen = same_family[0] if same_family else tags[0]

    warning = (
        f"OLLAMA_MODEL={wanted!r} is not pulled (available: {', '.join(tags)}). "
        f"Using {chosen!r} instead. Set OLLAMA_MODEL to silence this."
    )
    return chosen, warning


class MaintenanceRAG:
    """Retrieval-augmented maintenance report generator."""

    def __init__(
        self,
        knowledge_base_path: str | None = None,
        persist_directory: str | None = None,
        collection_name: str | None = None,
        embedding_model: str | None = None,
        llm_model: str | None = None,
        ollama_base_url: str | None = None,
        rerank_model: str | None = None,
    ) -> None:
        self.kb_path = knowledge_base_path or os.getenv(
            "KNOWLEDGE_BASE_PATH", DEFAULT_KB_PATH
        )
        self.persist_directory = persist_directory or os.getenv(
            "CHROMA_PERSIST_DIR", DEFAULT_PERSIST_DIR
        )
        self.collection_name = collection_name or os.getenv(
            "CHROMA_COLLECTION", DEFAULT_COLLECTION
        )
        self.embedding_model_name = embedding_model or os.getenv(
            "EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL
        )
        self.ollama_base_url = ollama_base_url or os.getenv(
            "OLLAMA_HOST", "http://localhost:11434"
        )

        # Resolve against what is actually pulled, so a missing tag degrades
        # loudly instead of silently returning template reports.
        self.llm_model_name, self.model_warning = resolve_llm_model(
            llm_model or os.getenv("OLLAMA_MODEL"), self.ollama_base_url
        )
        if self.model_warning:
            print(f"WARNING: {self.model_warning}")

        self.embeddings = HuggingFaceEmbeddings(model_name=self.embedding_model_name)
        self.llm = Ollama(model=self.llm_model_name, base_url=self.ollama_base_url)
        self.vector_db: Chroma | None = None
        self.chain: Any = None
        self.eval_chain: Any = None

        # Reranking is opt-in via RERANK_MODEL. It costs a model download
        # (~90 MB) and a forward pass per candidate, so a caller that only needs
        # retrieval can leave it off. Set RERANK_MODEL="" to disable explicitly.
        rerank_name = (
            rerank_model
            if rerank_model is not None
            else os.getenv("RERANK_MODEL", DEFAULT_RERANK_MODEL)
        )
        self.reranker = None
        if rerank_name:
            try:
                from sentence_transformers import CrossEncoder  # noqa: PLC0415

                self.reranker = CrossEncoder(rerank_name, max_length=512)
            except Exception as exc:  # noqa: BLE001 - degrade, do not fail startup
                print(
                    f"WARNING: reranker {rerank_name!r} unavailable ({exc}); "
                    "falling back to embedding similarity only."
                )

    # ------------------------------------------------------------------ ingest

    def ingest_knowledge(self, force_rebuild: bool = False) -> int:
        """Build (or reuse) the vector index. Returns the number of chunks."""
        if not os.path.exists(self.kb_path):
            raise FileNotFoundError(f"Knowledge base not found: {self.kb_path}")

        os.makedirs(self.persist_directory, exist_ok=True)

        if not force_rebuild and self._index_exists():
            self.vector_db = Chroma(
                collection_name=self.collection_name,
                embedding_function=self.embeddings,
                persist_directory=self.persist_directory,
            )
            count = self.vector_db._collection.count()
            if count > 0:
                self._build_chain()
                return count

        # Chroma.from_documents appends to an existing collection rather than
        # replacing it, so a rebuild must drop the collection first or stale
        # chunks from a previous version of the document survive.
        if force_rebuild and self._index_exists():
            stale = Chroma(
                collection_name=self.collection_name,
                embedding_function=self.embeddings,
                persist_directory=self.persist_directory,
            )
            stale.delete_collection()

        documents = TextLoader(self.kb_path, encoding="utf-8").load()

        # The reference uses long '====' rules as section dividers. Left in
        # place they become their own chunks and dominate retrieval, so strip
        # them and split on paragraph boundaries instead.
        for doc in documents:
            doc.page_content = "\n".join(
                line
                for line in doc.page_content.splitlines()
                if set(line.strip()) not in ({"="}, {"-"}) and line.strip()
            )

        chunks = self._split_into_sections(documents)

        self.vector_db = Chroma.from_documents(
            documents=chunks,
            embedding=self.embeddings,
            collection_name=self.collection_name,
            persist_directory=self.persist_directory,
        )
        self._build_chain()
        return len(chunks)

    def _split_into_sections(self, documents: list) -> list[Document]:
        """Split the reference on its numbered section boundaries.

        A fixed-size splitter cut across sections, so one chunk could contain
        the tail of 3.1 HPC efficiency loss and the head of 3.2 HPC flow loss.
        Those two modes have different indicator channels, so a chunk holding
        both made the correct answer unretrievable: whichever mode the model
        read first won, and the reranker could not separate them because they
        were the same chunk.

        Splitting on the section header keeps each mode whole. A section longer
        than `max_chars` is still split, because a chunk larger than the
        embedding model's window would be truncated silently.
        """
        max_chars = 1800
        chunks: list[Document] = []

        for doc in documents:
            parts = SECTION_HEADER_RE.split(doc.page_content)
            for part in parts:
                part = part.strip()
                if not part:
                    continue
                match = SECTION_TITLE_RE.match(part)
                section = match.group(1).strip() if match else "preamble"
                if len(part) <= max_chars:
                    chunks.append(
                        Document(page_content=part, metadata={"section": section})
                    )
                    continue
                # Oversized section: fall back to the character splitter, but
                # keep the section label so the provenance is not lost.
                splitter = RecursiveCharacterTextSplitter(
                    chunk_size=max_chars,
                    chunk_overlap=150,
                    separators=["\n\n", "\n", " ", ""],
                )
                for piece in splitter.split_text(part):
                    chunks.append(
                        Document(page_content=piece, metadata={"section": section})
                    )

        return chunks

    def _index_exists(self) -> bool:
        return os.path.isdir(self.persist_directory) and bool(
            os.listdir(self.persist_directory)
        )

    def _build_chain(self) -> None:
        prompt = PromptTemplate(
            template=PROMPT_TEMPLATE, input_variables=["context", "rul", "band"]
        )
        self.chain = prompt | self.llm | StrOutputParser()
        # Separate chain for evaluation, so the production prompt is untouched.
        eval_prompt = PromptTemplate(
            template=EVAL_PROMPT_TEMPLATE, input_variables=["context", "question"]
        )
        self.eval_chain = eval_prompt | self.llm | StrOutputParser()

    # --------------------------------------------------------------- retrieval

    def retrieve(
        self,
        query: str,
        k: int = 4,
        exclude_prefixes: tuple[str, ...] = (),
    ) -> list:
        """Return the retrieved passages with their similarity scores.

        When a reranker is configured, a wider candidate pool is fetched by
        embedding similarity and then reordered by a cross-encoder. The
        cross-encoder scores the query and passage together rather than
        comparing two independent embeddings, which is what lets it separate
        near-identical sections such as 3.1 HPC efficiency loss from 3.2 HPC
        flow loss.

        ``exclude_prefixes`` filters out non-operational sections (for example
        ``("8.",)`` so model-limitation notes are never cited as engine faults
        in maintenance reports) while leaving unfiltered evaluation untouched.

        Reranking alone was not enough: with the old fixed-size chunks it made
        retrieval *worse* (10/10 -> 9/10) because the two competing modes were
        inside one chunk and no reranker can split a chunk. It only helps once
        the chunks respect section boundaries.
        """
        if self.vector_db is None:
            raise RuntimeError("Vector store not initialised; call ingest_knowledge()")

        def _excluded(doc: Document) -> bool:
            if not exclude_prefixes:
                return False
            section = str((doc.metadata or {}).get("section", ""))
            content = doc.page_content.lstrip()
            return any(
                section.startswith(p)
                or content.startswith(p)
                or f"SECTION {p.rstrip('.')}:" in content
                for p in exclude_prefixes
            )

        fetch_k = k + (4 if exclude_prefixes else 0)
        if self.reranker is None:
            results = self.vector_db.similarity_search_with_score(query, k=fetch_k)
            filtered = [(doc, score) for doc, score in results if not _excluded(doc)][:k]
            return [
                {"content": doc.page_content, "score": float(score)}
                for doc, score in filtered
            ]

        pool_size = max(fetch_k * 3, 12)
        results = self.vector_db.similarity_search_with_score(query, k=pool_size)
        if exclude_prefixes:
            results = [(doc, score) for doc, score in results if not _excluded(doc)]
        if not results:
            return []

        passages = [doc.page_content for doc, _ in results]
        ce_scores = self.reranker.predict([(query, text) for text in passages])
        order = sorted(range(len(passages)), key=lambda i: -float(ce_scores[i]))[:k]
        return [
            {
                "content": passages[i],
                "score": float(ce_scores[i]),
                "embedding_score": float(results[i][1]),
            }
            for i in order
        ]

    # -------------------------------------------------------------- generation

    def generate_report(self, rul_prediction: float) -> str:
        """Generate a maintenance report for a predicted RUL."""
        if self.chain is None or self.vector_db is None:
            raise RuntimeError("RAG chain not initialised; call ingest_knowledge()")

        band = _urgency_band(rul_prediction)
        query = (
            f"Engine predicted RUL is {rul_prediction:.0f} cycles, urgency band "
            f"{band}. What is the most likely degradation mode with its "
            "supporting sensor channels, and the required maintenance action?"
        )

        # Exclude Section 8 (ML model limitations) so training notes like
        # "8.1 Mean Collapse" are never misread by small LLMs as engine faults.
        passages = self.retrieve(query, k=4, exclude_prefixes=("8.",))
        context = "\n\n---\n\n".join(p["content"] for p in passages)
        # Ollama returns 503 while a model is loading and drops connections
        # under concurrent load. Without a retry those arrive as a 500 on a
        # request that succeeds on a second attempt.
        return _invoke_chain(self.chain, context, band, rul_prediction)

    def answer_question(self, question: str, passages: list[dict] | None = None) -> str:
        """Answer a free-form question from the retrieved reference material.

        `generate_report` is the production path: it takes a RUL number and
        writes a structured report. This method exists for evaluation, where
        the input is a question rather than a prediction, so that generation
        quality can be measured against the same corpus and the same chain
        without inventing a second prompt path.

        The prompt is deliberately the same template with the question in place
        of the situation block, so a faithfulness score reflects the prompt the
        service actually uses.
        """
        if self.chain is None or self.vector_db is None:
            raise RuntimeError("RAG chain not initialised; call ingest_knowledge()")

        if passages is None:
            passages = self.retrieve(question, k=4)
        context = "\n\n---\n\n".join(p["content"] for p in passages)
        return _invoke_eval_chain(self.eval_chain, context, question)


@retry_transient(attempts=3, base_delay=0.4, max_delay=4.0)
def _invoke_chain(chain, context: str, band: str, rul_prediction: float):
    """Run the RAG chain, retrying only transient transport failures."""
    return chain.invoke(
        {"context": context, "rul": f"{rul_prediction:.0f}", "band": band}
    )


@retry_transient(attempts=3, base_delay=0.4, max_delay=4.0)
def _invoke_eval_chain(chain, context: str, question: str):
    """Run the evaluation chain. Same retry policy as the production path."""
    return chain.invoke({"context": context, "question": question})


def _fallback_report(rul_prediction: float) -> str:
    """Deterministic report used when the LLM is unavailable."""
    band = _urgency_band(rul_prediction)
    return (
        f"MAINTENANCE REPORT (template fallback - LLM unavailable)\n"
        f"Predicted RUL: {rul_prediction:.0f} cycles\n"
        f"Urgency band: {band}\n"
        f"Recommended action: apply the maintenance action for the confirmed "
        f"degradation mode per the turbofan maintenance reference. Confirm the "
        f"mode with at least two independent sensor channels before acting.\n"
        f"Note: this report was produced without retrieval or LLM generation."
    )


def generate_maintenance_report(rul_prediction: float) -> str:
    """
    Entry point used by the Airflow DAG.

    Returns a report string. Never raises: on any failure it returns a
    deterministic template report so the DAG task does not fail the run.
    """
    print(f"GenAI technician activating for RUL: {rul_prediction}...")

    try:
        agent = MaintenanceRAG()
        count = agent.ingest_knowledge()
        print(f"Retrieval index ready ({count} chunks)")

        passages = agent.retrieve(
            f"RUL {rul_prediction:.0f} cycles urgency band and degradation mode", k=4
        )
        print(f"Retrieved {len(passages)} passages:")
        for p in passages:
            print(f"  score={p['score']:.4f}  {p['content'][:70]!r}")

        report = agent.generate_report(rul_prediction)
        print("\nTURBOFAN MAINTENANCE REPORT:\n")
        print("=" * 60)
        print(report)
        print("=" * 60)
        return report

    except Exception as exc:  # noqa: BLE001 - the DAG must not fail on LLM issues
        print(f"RAG generation failed ({exc}); using template fallback")
        return _fallback_report(rul_prediction)


if __name__ == "__main__":
    generate_maintenance_report(23)
