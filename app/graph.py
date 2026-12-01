import json

from functools import lru_cache

from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langchain_core.messages import RemoveMessage, SystemMessage
from langgraph.types import Command
from langchain_core.messages import HumanMessage
from app.config import get_llm
from app.rag import search
from app.state import AnalysisState, last_question
from app.tools import clean_data, keyword_extract, sentiment_stats
from app.hitl import human_review

from app.orchestrator import KNOWN_IDS, plan_tasks, route_by_plan
from app.workers import attach, compare, rating_subgraph, topic_subgraph

TOP_K = 3
MAX_TOOL_ROUNDS = 2
TOOLS = [clean_data, sentiment_stats, keyword_extract]


@lru_cache(maxsize=1)
def llm_with_tools():
    return get_llm().bind_tools(TOOLS)



def retrieve(state: AnalysisState):
    query = last_question(state)
    if not query:
        return {"retrieved": []}
    return {"retrieved": search(query, k=TOP_K)}


def _brief(state: AnalysisState) -> str:

    s = state.get("sentiment") or {}
    c = state.get("comparison") or {}
    lines = []
    for key, label in (("rating_finding", "评分结论"),
                       ("topics_finding", "话题结论"),
                       ("rating_note", "口径说明")):
        if s.get(key):
            lines.append(f"- {label}：{s[key]}")
    if s.get("coverage"):
        cov = s["coverage"]
        if isinstance(cov, dict):
            cov = json.dumps(cov, ensure_ascii=False)
        lines.append(f"- 词典可靠性：{cov}")
    for key, label in (("rating_error", "评分维度"), ("topics_error", "话题维度"),
                       ("compare_error", "跨口径对比")):
        if s.get(key):
            lines.append(f"- {label}失败：{s[key]}（报告里必须写明这个维度缺失，不许编造）")
    if c:
        lines.append(f"- 综合结论：{c.get('finding', '')}")
        if c.get("cross_category"):
            parts = []
            for cat, v in (c.get("by_category") or {}).items():
                avgs = v.get("均分") or {}
                parts.append(cat + " " + " -> ".join(f"{k} {avgs.get(k)}" for k in (v.get("从低到高") or [])))
            lines.append("- 跨品类（只有组内排序，品类之间不可比）：" + "；".join(parts))
        else:
            lines.append(f"- 最差/最好：{c.get('worst')} / {c.get('best')}")
            lines.append(f"- 均分：{c.get('avg_by_sku')}")
    return "\n".join(lines)


def call_model(state: AnalysisState):
    ctx = "\n".join(
        f"- [{h['brand']} {h['rating']}★ sim={h['similarity']:.2f}] {h['text']}"
        for h in state.get("retrieved") or []
    )
    brief = _brief(state)
    rounds = state.get("tool_rounds") or 0
    sys = ("只根据下列真实评论回答，引用时说明品牌与评分；评论里没有的，直接说没有。\n"
           f"工具的 product_ids 只能从这些里选：{KNOWN_IDS}\n")
    if brief:
        sys += ("分析节点已经算出下面这些结论，直接采用，"
                "不要为了同样的数字再调一次工具；只有结论明确不够时才补调。\n"
                + brief + "\n")
    if any((state.get("sentiment") or {}).get(k)
           for k in ("rating_error", "topics_error", "compare_error")):
        sys += "有分析维度失败：报告里必须明确说缺哪个维度、为什么没有，不许用推测填补。\n"
    sys += "检索到的相关评论：\n" + ctx
    if rounds >= MAX_TOOL_ROUNDS:
        sys += "工具次数已用完：不许再调用工具，直接用上面已有的数据作答。\n"
    msgs = [SystemMessage(content=sys), *state["messages"]]
    drop = None
    last = (state.get("messages") or [None])[-1]
    if rounds >= MAX_TOOL_ROUNDS and getattr(last, "tool_calls", None):
        # 这轮不许再调工具，但历史里那条"空想工具"必须删掉：
        # OpenAI 协议要求 tool_calls 后面必须跟着配对结果，留着它整条会话都不能再用
        if getattr(last, "id", None):
            msgs = [m for m in msgs if getattr(m, "id", None) != last.id]
            drop = RemoveMessage(id=last.id)
    reply = (get_llm() if rounds >= MAX_TOOL_ROUNDS else llm_with_tools()).invoke(msgs)
    out = {"messages": ([drop] if drop else []) + [reply]}
    if getattr(reply, "tool_calls", None):
        out["tool_rounds"] = rounds + 1
    return out


def route_after_agent(state: AnalysisState):

    rounds = state.get("tool_rounds") or 0
    last = (state.get("messages") or [None])[-1]
    wants_tools = bool(getattr(last, "tool_calls", None))
    if rounds >= MAX_TOOL_ROUNDS:
        # 轮次用完了却还想调工具：再回一次 agent，这一轮在 call_model 里已经禁用工具
        return "agent" if wants_tools else "human_review"
    return {"tools": "tools", "__end__": "human_review"}[tools_condition(state)]


def build_graph(checkpointer=None):
    builder = StateGraph(AnalysisState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("orchestrator", plan_tasks)
    builder.add_node("rating_analysis", attach(rating_subgraph(), ("sentiment",), "rating"))
    builder.add_node("topic_analysis", attach(topic_subgraph(), ("sentiment",), "topics"))
    builder.add_node("compare", compare)
    builder.add_node("agent", call_model)
    builder.add_node("tools", ToolNode(TOOLS, handle_tool_errors=True))
    builder.add_node("human_review", human_review)

    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "orchestrator")
    builder.add_conditional_edges("orchestrator", route_by_plan,
                                  ["rating_analysis", "topic_analysis", "agent"])
    builder.add_edge("rating_analysis", "compare")
    builder.add_edge("topic_analysis", "compare")
    builder.add_edge("compare", "agent")

    builder.add_conditional_edges("agent", route_after_agent, ["tools", "human_review", "agent"])
    builder.add_edge("tools", "agent")
    builder.add_edge("human_review", END)
    return builder.compile(checkpointer=checkpointer)
