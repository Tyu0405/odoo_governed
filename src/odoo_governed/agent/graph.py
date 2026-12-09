"""LangGraph agent so thu chi: agent -> tools -> (loop) -> verify -> END.

- `agent`: chat model da bind_tools (4 tool pf_* + RAG).
- `tools`: chay tung tool_call; tool ghi tu interrupt() o day.
- `verify`: node cuoi - moi cau tra loi CO SO LIEU phai qua CitationVerifier
  voi nguon that (odoo_records tu ToolCallRecorder); thieu/sai nguon ->
  thay bang ABSTAIN_MESSAGE (fail-closed anti-hallucination).
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import RemoveMessage, add_messages

from odoo_governed.agent.tools import WRITE_TOOLS, ToolCallRecorder
from odoo_governed.errors import GovernedError
from odoo_governed.rag.citations import ABSTAIN_MESSAGE, CitationVerifier

_CITATION_SPAN_RE = re.compile(r"\[(?:ODOO|DOC):[^\]]*\]")
_NUMBER_RE = re.compile(r"\d")


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]


def _has_figures(text: str) -> bool:
    """True neu answer (bo phan citation) con chua chu so = 'co so lieu'."""
    stripped = _CITATION_SPAN_RE.sub("", text)
    return bool(_NUMBER_RE.search(stripped))


def build_graph(
    *,
    model: BaseChatModel,
    tools: list[Any],
    recorder: ToolCallRecorder,
    checkpointer: Any,
    verifier: CitationVerifier | None = None,
) -> Any:
    """Compile graph agent cho 1 luot chat (tools/recorder bind vao node)."""
    verifier = verifier or CitationVerifier(require_citations=True)
    tools_by_name = {t.name: t for t in tools}
    model_with_tools = model.bind_tools(tools)

    def agent_node(state: AgentState) -> dict[str, Any]:
        return {"messages": [model_with_tools.invoke(state["messages"])]}

    def tools_node(state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        out: list[ToolMessage] = []
        write_seen = 0
        for tc in getattr(last, "tool_calls", []) or []:
            name = tc.get("name") or ""
            if name in WRITE_TOOLS:
                write_seen += 1
                if write_seen > 1:
                    # Fail-closed theo thiet ke LangGraph: interrupt() trong
                    # cung 1 node replay theo index, nen nhieu lenh ghi song
                    # song se bi ghi lap. Chi cho 1 lenh ghi moi lan - cac
                    # lenh sau bi chan, LLM phai de xuat lai tung lenh.
                    out.append(
                        ToolMessage(
                            content=(
                                "LOI: he thong chi xu ly 1 lenh ghi moi lan de tranh "
                                "ghi trung. Lenh nay CHUA duoc thuc hien - hay de xuat "
                                "lai sau khi lenh truoc duoc nguoi dung xu ly."
                            ),
                            tool_call_id=tc.get("id") or "",
                        )
                    )
                    continue
            t = tools_by_name.get(name)
            if t is None:
                out.append(
                    ToolMessage(
                        content=f"LOI: tool '{name}' khong ton tai trong pham vi agent",
                        tool_call_id=tc.get("id") or "",
                    )
                )
                continue
            try:
                result = t.invoke(tc.get("args") or {})
            except GovernedError as exc:
                result = f"LOI {exc.code}: {exc.message}"
            out.append(ToolMessage(content=str(result), tool_call_id=tc.get("id") or ""))
        return {"messages": out}

    def verify_node(state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        if not isinstance(last, AIMessage) or last.tool_calls:
            return {}
        text = str(last.content or "")
        if not _has_figures(text):
            return {}  # khong co so lieu -> khong bat buoc citation
        check = verifier.verify(
            text,
            valid_chunk_ids=set(),
            valid_odoo_records=recorder.odoo_records,
        )
        if check.ok:
            return {}
        recorder.abstained = True
        # Thay cau tra loi bang abstain - khong de noi dung khong nguon loi ra.
        msgs: list[BaseMessage] = [AIMessage(content=ABSTAIN_MESSAGE, id=f"abstain-{uuid.uuid4().hex[:8]}")]
        if last.id:
            msgs.insert(0, RemoveMessage(id=last.id))
        return {"messages": msgs}

    def route_agent(state: AgentState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            return "tools"
        return "verify"

    builder = StateGraph(AgentState)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", tools_node)
    builder.add_node("verify", verify_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", route_agent, {"tools": "tools", "verify": "verify"})
    builder.add_edge("tools", "agent")
    builder.add_edge("verify", END)
    return builder.compile(checkpointer=checkpointer)
