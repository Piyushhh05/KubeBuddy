#!/usr/bin/env python3
"""Regenerate ``langflow/workflow.json`` from Langflow's own component classes.

Why a generator?
    Langflow flow files are large, machine-written JSON. Hand-editing them is error
    prone and produces noisy Git diffs. This script builds every node from the real
    component definitions installed with Langflow, so the output always matches the
    pinned Langflow version, and prompt / settings changes are reviewed as plain text
    (``prompts/system_prompt.txt``) instead of as JSON.

Usage:
    python scripts/build_workflow.py            # writes langflow/workflow.json
"""

from __future__ import annotations

import json
from pathlib import Path

from langflow.base.prompts.api_utils import process_prompt_template
from lfx.components.files_and_knowledge.directory import DirectoryComponent
from lfx.components.files_and_knowledge.knowledge import KnowledgeComponent
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.components.models_and_agents import LanguageModelComponent, PromptComponent
from lfx.components.processing.parser import ParserComponent
from lfx.components.processing.split_text import SplitTextComponent

ROOT = Path(__file__).resolve().parent.parent
PROMPT_FILE = ROOT / "prompts" / "system_prompt.txt"
OUT_FILE = ROOT / "langflow" / "workflow.json"

# --- Tunable settings (documented in README "Configuration") ----------------------
KB_NAME = "k8s_support_kb"
KNOWLEDGE_DIR = "knowledge"
CHUNK_SIZE = 800  # characters; one chunk ~= one short section of a document
CHUNK_OVERLAP = 120
TOP_K = 4  # chunks passed to the LLM
LLM_PROVIDER = "OpenAI"
LLM_MODEL = "gpt-4o-mini"
TEMPERATURE = 0.1  # low: support answers should be consistent, not creative

# Retrieved chunk format handed to the prompt. {file_path} comes from ingestion
# metadata, {content} is the chunk text. Missing keys render as empty strings.
CONTEXT_PATTERN = "[Source: {file_path}]\n{content}\n---"


def make_node(component, node_id: str, x: int, y: int, description: str | None = None) -> dict:
    """Serialise a component into a Langflow canvas node."""
    data = component.to_frontend_node()["data"]
    data["id"] = node_id
    if description:
        data["node"]["description"] = description
    return {
        "id": node_id,
        "type": "genericNode",
        "position": {"x": x, "y": y},
        "data": data,
        "selected": False,
        "dragging": False,
    }


def set_values(node: dict, **values) -> None:
    template = node["data"]["node"]["template"]
    for key, value in values.items():
        if key not in template:
            msg = f"{node['data']['type']} has no field '{key}'"
            raise KeyError(msg)
        template[key]["value"] = value


def select_output(node: dict, output_name: str) -> None:
    for out in node["data"]["node"]["outputs"]:
        out["selected"] = out["types"][0] if out["name"] == output_name else out.get("selected")


def freeze_timestamps(value):
    """Components embed 'now' in default messages; pin it so the output is reproducible."""
    if isinstance(value, dict):
        return {k: ("2000-01-01 00:00:00 UTC" if k == "timestamp" else freeze_timestamps(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [freeze_timestamps(v) for v in value]
    return value


def handle(obj: dict) -> str:
    """Langflow encodes handle objects as JSON with quotes replaced by 'œ'."""
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).replace('"', "œ")


def edge(src: dict, out_name: str, dst: dict, field: str) -> dict:
    out = next(o for o in src["data"]["node"]["outputs"] if o["name"] == out_name)
    tpl = dst["data"]["node"]["template"][field]
    s = {
        "dataType": src["data"]["type"],
        "id": src["id"],
        "name": out_name,
        "output_types": out["types"],
    }
    t = {
        "fieldName": field,
        "id": dst["id"],
        "inputTypes": tpl.get("input_types") or None,
        "type": tpl["type"],
    }
    return {
        "id": f"xy-edge__{src['id']}{handle(s)}-{dst['id']}{handle(t)}",
        "source": src["id"],
        "target": dst["id"],
        "sourceHandle": handle(s),
        "targetHandle": handle(t),
        "data": {"sourceHandle": s, "targetHandle": t},
        "animated": False,
        "selected": False,
    }


def build() -> dict:
    # ---------------- Lane 1: ingestion (run when documents change) ---------------
    loader = make_node(
        DirectoryComponent(), "Directory-kbload", 0, 0,
        "Loads every .txt / .md file from the knowledge folder.",
    )
    set_values(loader, path=KNOWLEDGE_DIR, types=["txt", "md"], depth=0, silent_errors=False)

    splitter = make_node(
        SplitTextComponent(), "SplitText-kbsplit", 420, 0,
        "Cuts documents into overlapping chunks so retrieval returns focused passages.",
    )
    set_values(splitter, chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP, separator="\n\n")

    kb_ingest = make_node(
        KnowledgeComponent(), "Knowledge-ingest", 840, 0,
        "Embeds each chunk and stores it in the persistent knowledge base (vector store).",
    )
    set_values(kb_ingest, mode="Ingest", knowledge_base=KB_NAME, allow_duplicates=False)
    select_output(kb_ingest, "dataframe_output")

    # ---------------- Lane 2: question answering (runs per user question) ---------
    chat_in = make_node(
        ChatInput(), "ChatInput-question", 0, 620, "The support engineer's question."
    )

    kb_search = make_node(
        KnowledgeComponent(), "Knowledge-search", 420, 520,
        "Embeds the question and returns the most similar chunks from the knowledge base.",
    )
    set_values(
        kb_search, mode="Retrieve", knowledge_base=KB_NAME, top_k=TOP_K, include_metadata=True
    )
    select_output(kb_search, "retrieve_data")

    parser = make_node(
        ParserComponent(), "Parser-context", 840, 560,
        "Formats retrieved chunks as one labelled context block.",
    )
    set_values(parser, mode="Parser", pattern=CONTEXT_PATTERN, sep="\n")

    prompt = make_node(
        PromptComponent(), "Prompt-support", 1260, 480,
        "Support-assistant instructions + retrieved context + the user question.",
    )
    template_text = PROMPT_FILE.read_text(encoding="utf-8").strip()
    prompt_template = prompt["data"]["node"]["template"]
    prompt_template["template"]["value"] = template_text
    process_prompt_template(
        template=template_text,
        name="template",
        custom_fields=prompt["data"]["node"].setdefault("custom_fields", {}),
        frontend_node_template=prompt_template,
    )

    llm = make_node(
        LanguageModelComponent(), "LanguageModel-answer", 1680, 480,
        "Generates the final answer, grounded in the retrieved context.",
    )
    set_values(llm, temperature=TEMPERATURE, stream=False)
    llm["data"]["node"]["template"]["model"]["value"] = [
        {
            "category": LLM_PROVIDER,
            "icon": LLM_PROVIDER,
            "metadata": {
                "api_key_param": "api_key",
                "model_class": "ChatOpenAI",
                "model_name_param": "model",
            },
            "name": LLM_MODEL,
            "provider": LLM_PROVIDER,
        }
    ]
    select_output(llm, "text_output")

    chat_out = make_node(
        ChatOutput(), "ChatOutput-answer", 2100, 560, "The answer shown in the Playground / API."
    )

    nodes = [loader, splitter, kb_ingest, chat_in, kb_search, parser, prompt, llm, chat_out]
    edges = [
        edge(loader, "dataframe", splitter, "data_inputs"),
        edge(splitter, "dataframe", kb_ingest, "input_df"),
        edge(chat_in, "message", kb_search, "search_query"),
        edge(kb_search, "retrieve_data", parser, "input_data"),
        edge(parser, "parsed_text", prompt, "context"),
        edge(chat_in, "message", prompt, "question"),
        edge(prompt, "prompt", llm, "input_value"),
        edge(llm, "text_output", chat_out, "input_value"),
    ]

    return {
        "name": "Kubernetes Support Assistant",
        "description": (
            "RAG support assistant: question -> knowledge retrieval -> grounded prompt -> "
            "LLM -> answer. Lane 1 (top) indexes the knowledge folder; lane 2 (bottom) answers."
        ),
        "icon": None,
        "icon_bg_color": None,
        "gradient": None,
        "is_component": False,
        "endpoint_name": "k8s-support",
        "tags": ["rag", "kubernetes", "support"],
        "data": {
            "nodes": nodes,
            "edges": edges,
            "viewport": {"x": 40, "y": 40, "zoom": 0.45},
        },
    }


if __name__ == "__main__":
    flow = freeze_timestamps(build())
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(flow, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_FILE.relative_to(ROOT)}  ({len(flow['data']['nodes'])} nodes, "
          f"{len(flow['data']['edges'])} edges)")
