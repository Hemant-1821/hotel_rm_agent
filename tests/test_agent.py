"""Agent wiring tests: tool surface, subagent routing, and HITL behaviour.

The HITL test drives the real compiled graph with a scripted fake LLM, so it
proves the graph pauses *before* get_as_of_otb touches the database.
"""

from __future__ import annotations

import importlib

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.types import Command

from agent.subagents import segment_analyst_subagent

agent_module = importlib.import_module("agent.agent")  # module, not the exported graph


class ScriptedModel(FakeMessagesListChatModel):
    """Fake chat model that returns pre-baked messages and accepts tool binding."""

    def bind_tools(self, tools, **kwargs):
        return self


def _as_of_call() -> AIMessage:
    return AIMessage(content="", tool_calls=[{
        "id": "call_1",
        "name": "get_as_of_otb",
        "args": {"stay_month": "2025-07", "as_of_utc": "2025-06-01T00:00:00Z"},
    }])


def _thread(tid: str) -> dict:
    return {"configurable": {"thread_id": tid}, "recursion_limit": 15}


def test_main_agent_exposes_exactly_the_five_tools():
    names = [t.name for t in agent_module.TOOLS]
    assert names == ["get_otb_summary", "get_segment_mix", "get_pickup_delta",
                     "get_as_of_otb", "get_block_vs_transient_mix"]
    assert not any("sql" in n for n in names)


def test_only_as_of_otb_requires_approval():
    assert agent_module.INTERRUPT_ON == {"get_as_of_otb": True}


def test_segment_subagent_is_scoped_to_segment_tools():
    sub = segment_analyst_subagent
    assert sub["name"] == "segment-analyst"
    assert {t.name for t in sub["tools"]} == {"get_segment_mix", "get_block_vs_transient_mix"}
    assert "model" not in sub  # inherits the parent model


def test_compiled_graph_has_hitl_and_skills_middleware():
    nodes = set(agent_module.agent.get_graph().nodes)
    assert "HumanInTheLoopMiddleware.after_model" in nodes
    assert "SkillsMiddleware.before_agent" in nodes


def test_as_of_otb_pauses_for_approval_before_touching_db(monkeypatch):
    calls = []
    as_of_module = importlib.import_module("tools.as_of_otb")
    monkeypatch.setattr(as_of_module, "get_db", lambda: calls.append("db") or pytest.fail("db hit"))

    graph = agent_module.build_agent(model=ScriptedModel(responses=[_as_of_call()]))
    graph.invoke({"messages": [{"role": "user", "content": "July pace vs 1 June?"}]},
                 config=_thread("hitl-pause"))

    snapshot = graph.get_state(_thread("hitl-pause"))
    assert snapshot.next, "graph should be paused on an interrupt"
    request = snapshot.tasks[0].interrupts[0].value["action_requests"][0]
    assert request["name"] == "get_as_of_otb"
    assert request["args"]["as_of_utc"] == "2025-06-01T00:00:00Z"
    assert calls == []


def test_rejected_as_of_otb_never_runs(monkeypatch):
    as_of_module = importlib.import_module("tools.as_of_otb")
    monkeypatch.setattr(as_of_module, "get_db", lambda: pytest.fail("rejected tool executed"))

    graph = agent_module.build_agent(model=ScriptedModel(responses=[
        _as_of_call(), AIMessage(content="Understood, skipping the rebuild."),
    ]))
    cfg = _thread("hitl-reject")
    graph.invoke({"messages": [{"role": "user", "content": "July pace?"}]}, config=cfg)
    graph.invoke(Command(resume={"decisions": [{"type": "reject"}]}), config=cfg)

    snapshot = graph.get_state(cfg)
    assert not snapshot.next
    assert snapshot.values["messages"][-1].content == "Understood, skipping the rebuild."
