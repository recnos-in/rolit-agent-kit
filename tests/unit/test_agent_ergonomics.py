"""An agent must be able to find and use the agent-building surface from `import rolit`."""

import inspect

import pytest

import rolit
from rolit import Agent, Limits, Policy, Runner, SideEffect, Tool


def test_dir_rolit_lists_the_agent_surface():
    listed = dir(rolit)
    for name in ("Agent", "Tool", "Runner", "Policy", "Limits", "Rolit", "AsyncRolit"):
        assert name in listed, f"{name} missing from dir(rolit)"


def test_star_import_exposes_a_documented_all():
    assert "Agent" in rolit.__all__ and "Tool" in rolit.__all__


def test_unknown_attribute_names_the_surface():
    with pytest.raises(AttributeError, match="Agent building"):
        _ = rolit.NotAThing


def test_import_rolit_does_not_eagerly_import_agents():
    """Lazy: the cheap import must not pull the runner in."""
    import subprocess
    import sys

    code = "import sys, rolit; assert 'rolit.agents.runner' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)


def test_tool_scope_and_side_effect_are_keyword_only():
    from pydantic import BaseModel

    class Args(BaseModel):
        n: int

    params = inspect.signature(Tool).parameters
    assert params["scope"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["side_effect"].kind is inspect.Parameter.KEYWORD_ONLY
    # A positional scope must not silently bind.
    with pytest.raises(TypeError):
        Tool("t", "d", Args, lambda a: {"ok": a.n}, "s")  # type: ignore[misc]


def test_runner_rejects_a_non_port_with_an_explanatory_error():
    with pytest.raises(TypeError, match="ModelPort"):
        Runner(object())


def test_the_readme_example_builds():
    """Keep the README honest: the agent it shows must construct without a network call."""
    from pydantic import BaseModel

    class SearchArgs(BaseModel):
        query: str

    tool = Tool(
        "search",
        "Search the web for a query.",
        SearchArgs,
        lambda a: {"results": []},
        scope="web",
        side_effect=SideEffect.READ,
    )
    agent = Agent(
        name="researcher",
        version="1",
        model="your-model-id",
        instructions="Answer using search.",
        tools=(tool,),
        policy=Policy(permissions=frozenset({"web"})),
        limits=Limits(max_steps=6),
    )
    agent.validate_for_run()
    assert agent.content_hash().startswith("sha256:")
