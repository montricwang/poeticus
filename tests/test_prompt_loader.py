"""测试 Prompt 模板的注册、加载和组合。"""

import pytest

from backend.ai.prompt_loader import load_prompt, compose_prompt


@pytest.mark.parametrize(
    "name",
    [
        "output_style",
        "agent_decide",
        "analyze_poem",
        "chat",
        "evidence_answer",
    ],
)
def test_registered_prompts_are_not_empty(name):
    assert load_prompt(name).strip()


def test_unknown_prompt_is_rejected():
    with pytest.raises(ValueError, match="未知 Prompt"):
        load_prompt("nonexistent")


def test_compose_prompt_preserves_order():
    result = compose_prompt("chat", "output_style")

    assert result == (load_prompt("chat") + "\n\n" + load_prompt("output_style"))


def test_agent_decide_prompt_contains_tool_selection_principles():
    prompt = load_prompt("agent_decide")

    assert "工具使用原则" in prompt
    assert "只能调用真正适合当前问题的工具" in prompt
    assert "选区与问题中出现不同对象时" in prompt
    assert "从哪里来、出自哪里、是什么典故" in prompt
    assert "最短且有辨识度的典故锚点" in prompt
    assert "这句是否化用前人诗句" in prompt
    assert "目标短句" in prompt
    assert "不要仅因为首轮 miss 就改用典故工具" in prompt


def test_output_style_contains_quote_rules():
    prompt = load_prompt("output_style")

    assert "「」" in prompt
    assert "『』" in prompt


def test_agent_system_prompt_includes_full_skill_catalog_from_single_registry():
    from backend.ai.critic_skills import SKILL_CATALOG, SKILL_TOOL

    prompt = compose_prompt("agent_decide", "output_style")
    assert all(f"- {key}：{description}" in prompt for key, description in SKILL_CATALOG.items())
    assert "优先" in prompt and "简单事实" in prompt
    function = SKILL_TOOL["function"]
    assert "parameters" in function and "description" in function
    properties = function["parameters"]["properties"]
    assert isinstance(properties, dict)
    assert properties["skills"]["items"]["enum"] == list(SKILL_CATALOG)
    assert "可选方法：" not in function["description"]
