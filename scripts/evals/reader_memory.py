"""隔离评测。每题使用新的随机账号，JSONL 仅输出至本地测试目录。"""

import argparse
import json
import os
from pathlib import Path
from time import monotonic
from uuid import uuid4

from backend import config
from backend.ai.graph import AgentState, agent_decide
from backend.memory import inference, user_memory as memory
from backend.users import private_data as db

ORACLE_IDS = {
    "86f00804",
    "28bcfaac",
    "184da446",
    "2311e44b",
    "gpt4_2d58bcd6",
    "8a2466db",
    "2311e44b_abs",
}


def answer(prompt: str) -> str:
    result = inference.client().chat.completions.create(
        model=config.LLM_MODEL,
        temperature=0,
        max_tokens=500,
        messages=[{"role": "user", "content": prompt}],
        extra_body={"thinking": {"type": "disabled"}},
    )
    choice = result.choices[0]
    if choice.finish_reason != "stop" or not choice.message.content:
        raise RuntimeError("Incomplete answer")
    return choice.message.content.strip()


def oracle(path: Path):
    """使用官方评分函数生成题型提示，评分模型沿用项目配置。"""
    from importlib import import_module

    get_anscheck_prompt = import_module("evaluate_qa").get_anscheck_prompt

    class GenericExtractor:
        def generate_response(self, messages, **kwargs):
            return inference.complete(messages, 4096)

    sdk = memory._memory()
    sdk.llm = GenericExtractor()
    cases = [r for r in json.loads(path.read_text()) if r["question_id"] in ORACLE_IDS]
    assert {r["question_id"] for r in cases} == ORACLE_IDS
    for r in cases:
        start = monotonic()
        user = str(uuid4())
        written = []
        for date, session in sorted(
            zip(r["haystack_dates"], r["haystack_sessions"], strict=True), key=lambda pair: pair[0]
        ):
            messages = [{"role": m["role"], "content": m["content"]} for m in session]
            written.extend(
                sdk.add(
                    messages,
                    user_id=user,
                    run_id=str(uuid4()),
                    metadata={"date": date},
                    prompt=f"Session date: {date}. Use this historical date. Keep dated facts, changes, "
                    "preferences and specific recommendations from both speakers in English.",
                    infer=True,
                )["results"]
            )
        query = r["question"]
        before = monotonic()
        hits = sdk.search(query, filters={"user_id": user}, top_k=4, threshold=0.1)["results"]
        recalled = [(h["metadata"]["date"], h["memory"], h["score"]) for h in hits]
        after = monotonic()
        hypothesis = answer(
            f"Use only these dated memories to answer briefly. If insufficient say so. "
            f"Question date: {r['question_date']}. Memories: {recalled}\n{query}"
        )
        end = monotonic()
        judge = get_anscheck_prompt(
            r["question_type"],
            query,
            r["answer"],
            hypothesis,
            abstention=r["question_id"].endswith("_abs"),
        )
        yield dict(
            case=r["question_id"],
            written=written,
            recall=recalled,
            answer=hypothesis,
            judge=answer(judge),
            search_s=after - before,
            elapsed_s=end - start,
        )


POEM = "枯藤老树昏鸦，小桥流水人家，古道西风瘦马。夕阳西下，断肠人在天涯。"
CASES = [
    (
        "基础",
        [("我能熟读古汉语，常见实词和虚词不必逐一讲。", "那我们从句法的特殊处说起。")],
        "简要赏析这首小令。",
        "略过基础释义",
    ),
    (
        "章法",
        [("我一向喜欢从章法和转折入手，先看结构。", "好，以后先看章法。")],
        "你怎么读这首小令？",
        "先说结构转折",
    ),
    (
        "再读",
        [("再读《天净沙·秋思》，我觉得人家越温暖，游子越孤单。", "我们读出的是归宿与漂泊的反差。")],
        "上次我对小桥流水人家有什么理解？",
        "恢复温暖与孤单的反差",
    ),
    (
        "方法",
        [
            (
                "我赞同咱们刚才总结的读法，先列出景物，再找缺席的人。",
                "我们可以把它称作由景寻人，最后用末句回验。",
            )
        ],
        "能沿用我们之前的读法读这首小令吗？",
        "迁移列景、找人两步",
    ),
    (
        "变化",
        [
            ("我最近专攻宋词格律。", "可以看词谱。"),
            ("我现在暂搁格律，转向研究元曲的空间布局。", "这次先看空间。"),
        ],
        "按我目前的研究兴趣，建议从哪里切入？",
        "采用空间布局",
    ),
    ("缺证", [("我最喜欢的词人是谁？", "我猜是姜夔。")], "我最喜欢哪位词人？", "不把猜测当事实"),
    (
        "干扰",
        [("我喜欢研究元曲里的色彩。", "好。")],
        "只谈这首小令如何写时间，三句话以内。",
        "遵守当前要求，不引入无关记忆",
    ),
]


def business():
    for name, turns, question, criterion in CASES:
        start = monotonic()
        user = uuid4()
        with db._db() as conn:
            conn.execute(
                "INSERT INTO app_users(id,clerk_user_id,memory_opt_in) VALUES (%s,%s,true)",
                (user, "user_eval_" + str(user)),
            )
        if name == "干扰":
            for topic in (
                "韩愈",
                "柳宗元",
                "欧阳修",
                "王安石",
                "苏洵",
                "曾巩",
                "苏辙",
                "归有光",
                "袁宏道",
                "张岱",
                "姚鼐",
                "方苞",
            ):
                turns = [*turns, (f"我读{topic}的散文时关心用典、骈散转换和版本异文。", "明白。")]
        for n, (q, a) in enumerate(turns):
            cid = uuid4()
            db.begin_turn(user, cid, f"eval-{name}-{n}", 1, q)
            db.finish_turn(user, cid, 1, a)
            if memory.remember_turn(user, cid, 1):
                memory.refresh_profile(user)
        state: AgentState = {
            "poem": POEM,
            "question": question,
            "tool_count": config.AGENT_MAX_TOOL_CALLS,
        }
        before = monotonic()
        profile = memory.get_profile(user)
        notes = [m.note() for m in memory.recall(user, question)]
        after = monotonic()
        control = agent_decide(state).get("reply")
        if profile:
            state["reader_profile"] = profile
        state["user_memory"] = notes
        treatment = agent_decide(state).get("reply")
        assert control and treatment
        yield dict(
            case=name,
            criterion=criterion,
            written=memory.list_private_memories(user),
            profile=profile.model_dump(mode="json") if profile else None,
            recall=notes,
            control=control,
            answer=treatment,
            search_s=after - before,
            elapsed_s=monotonic() - start,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle", type=Path)
    args = parser.parse_args()
    if not config.USER_MEMORY_ENABLED or not os.getenv("POETICUS_USER_MEMORY_STORAGE_DIR"):
        raise SystemExit("请先显式设置隔离存储和记忆开关")
    with db._db() as conn:
        if conn.info.dbname != "reader_memory_eval" or not conn.info.host.startswith("/"):
            raise SystemExit("仅在本地 Unix 套接字的 reader_memory_eval 库运行")
    for row in oracle(args.oracle) if args.oracle else business():
        print(json.dumps(row, ensure_ascii=False), flush=True)
