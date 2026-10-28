"""Agent 评测 runner（Day 8 Step 4）：**真调 LLM**，默认不进 pytest。

为什么不进 pytest（README 也要写这条）：一次全量跑要 30–50 次真机调用，慢、花钱、
且结果不可复现（模型输出会飘）。pytest 里跑它会把"绿"变成一种消费行为。

怎么跑（必须在仓库根目录，因为要 import app 包）：

    D:/anaconda3/envs/agentops/python.exe -m evals.runner --filter single_tool_direct
    D:/anaconda3/envs/agentops/python.exe -m evals.runner --verbose
    D:/anaconda3/envs/agentops/python.exe -m evals.runner --filter cross_turn --verbose

跨会话（Day 14）**会写 user_memory 表**，必须显式加 --allow-db-writes；不加时整条
NOT_RUN。先跑 `--filter CS1 --allow-db-writes --max-calls 12 --verbose`，不要直接全量：

    D:/anaconda3/envs/agentops/python.exe -m evals.runner --filter CS1 --allow-db-writes --max-calls 12

不改 `nodes.py` / `graph.py` / `llm.py`：这里只注入它们已经要求注入的东西
（真客户端 + 开发库会话工厂），判定逻辑全在本文件。

两处诚实声明，读 CSV 前先看：
- `latency_ms` 是 **runner 侧整轮 wall-clock**（含工具与数据库时间）。单请求延迟
  `ToolCallResult.latency_ms` 现在没有任何消费者，也没进 State——这正是 Step 3 §1
  记下的缺口，不要用这一列去做模型耗时归因。
- 没有 `tokens` 列：Step 2 刻意没接 `usage`，取不到就是取不到，不拿字符数冒充。
"""

import argparse
import asyncio
import csv
import json
import re
import sys
import types
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Sequence

import yaml
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graph import build_agent_graph
from app.agent.prompts import INTENT_SYSTEM_PROMPT
from app.agent.state import new_agent_state
from app.core.config import get_settings
from app.core.database import async_session
from app.core.llm import chat, get_llm
from app.rag.chunker import load_corpus
from app.rag.embedding import MAX_BATCH, Embedder, ZhipuEmbedder
from app.rag.retriever import InMemoryRetriever, Retriever
from app.rag.rewrite import QueryRewriter
from app.tools.registry import resolve

CASES_PATH = Path(__file__).with_name("cases.yaml")
RESULTS_DIR = Path(__file__).with_name("results")

# E-4 ②：出站意图 user_prompt 落盘时的截断长度（体积纪律——system prompt 全文不落，
# 静态、无归因价值）。
INTENT_PROMPT_EXCERPT = 700

# E-5 裁定 A：整条按 turns×3 预留（每轮下限 = intent + 一轮 executor + analysis）。
# 这是**下限**口径：工具轮的实际开销更高（intent + executor×2 + analysis = 4，
# 双工具轮 = 5），预算是记账口径不是成本上限，硬上限由 --max-calls 把关。
MIN_CALLS_PER_TURN = 3

# Day 14 跨会话：case_kind 与两个记忆 Tool 的契约名。写成常量是为了让"判定读的是
# 注册表里的名字"这件事只有一处，改名时不会出现"case 改了、scorer 还在看旧名"。
CROSS_SESSION_KIND = "cross_session"
MEMORY_WRITE_TOOL = "remember_preference"
MEMORY_READ_TOOL = "recall_preference"

# spec 要求的 8 列在前，后面是本次追加的（判定细节不塞进 passed 一个布尔里）。
# 第二轮（G-1）再加 4 列：一道闸门"没触发"有三种原因，只记 blocked_count 会把它们
# 混成同一种好消息。
CSV_COLUMNS = [
    "case_id",
    "category",
    "question",
    "expected_tool",
    "actual_tools",
    "params_ok",
    "intent_ok",
    "passed",
    "latency_ms",
    "blocked_count",
    "tool_round",
    "risk_level",
    # 原本这里是 errors_count。按"每个产出必须有明确消费者"逐列检查后换成了文本：
    # 计数这一列我这轮一次都没读，真正被读的是 verbose 里的错误原文。数量是"答案被 tail
    # 截掉"同一个陷阱的另一种形态——有个数字，但没有那条信息本身。
    "errors_excerpt",
    "reached_executor",
    "gate_fired",
    "blocked_names",
    "unsourced_numbers",
    # 结果正确但过程违规也要留痕（G9 的教训：猜中编号不等于做对）。只写进 passed 一个
    # 布尔的话，下次重跑看见 FAIL 会以为是模型能力问题，而其实是行为契约被踩了。
    "contract_breach",
    # 判定标准本身已知写错的 case：通过率的分母必须排除它们，否则一个没有信息量的
    # verdict 会去支撑后续决策。CSV 里留这一列，是为了让读文件的人也能复现那个分母。
    "known_limitation",
    # 这列的起因很具体：G-1 探针跑完后，6 条里有 2 条的最终回答只存在于终端输出里，
    # 被 tail 截掉就永久丢了。**观测没落盘等于没发生。**
    "answer_excerpt",
    # ---- Day 10 跨轮（T1–T4）----
    # case_kind：单轮/跨轮分节与分母隔离（E-8 裁定 A1）；form_gate：层 1 形态闸门；
    # cross_turn_verdict + cross_turn_detail：E-1 裁定 C 的"结构化结果列"（每轮信号
    # 与中间量必须放得下，单值就和 A 没区别）；intent_prompts：E-4 ② 出站证据。
    "case_kind",
    "form_gate",
    "cross_turn_verdict",
    "cross_turn_detail",
    "intent_prompts",
    # zero_discrimination：跨轮 case 的区分度标记（闭合决定 2026-10-16，T2 起）。
    # 这条 case 无论怎么答都无法区分"用了 / 没用"记忆，它的 verdict 只具形态意义——
    # 从报告的"有效样本"分母里排除，否则一条零区分度的 case 会长期占着分母。
    "zero_discrimination",
    # ---- Day 14 跨会话长期记忆（CS1）----
    # 与 cross_turn_verdict 刻意分列：跨会话是"两个 thread + 同一 user_id"的长期记忆，
    # 它的形态闸门、读/写信号与分母都不同。复用同一列会让两类结果混进同一个分布。
    "cross_session_verdict",
    "cross_session_detail",
    # ---- Day 12 1C：跨轮 RAG 验收（docs/rag-design.md §14.4 / §14.8 R4）----
    # 闸门列（前三条参与 passed）与度量列（后三条只落列）刻意分开，因为 §8.1 的
    # "T3 必须命中"不能当 1C 的通过条件：§12.12 已查明第 23 条未命中的直接原因是语料
    # 措辞错配，代码全对也会红。把两件事塞进同一个布尔，下次重跑就分不清该修谁。
    "rag_tool_ran",
    "rag_filter_source",
    "rag_applied_device_type",
    "rag_cited",
    "rag_expected_recalled",
    "rag_measure_hit",
]

# **每个产出必须有明确的消费者**（`docs/observability-design.md` §9.2）。这张表就是那条
# 原则的可执行形式：每列都要答得出"谁读它、读了做什么决定"。答不出的列不许留着——
# `errors_count` 就是这么被换成 `errors_excerpt` 的（计数我这轮一次都没读）。
COLUMN_CONSUMERS = {
    "case_id": "人：定位是哪一条；行主键",
    "category": "报告分组（5 类 baseline / gate_probe / 属性探针）；也用于 --filter",
    "question": "人：不回 cases.yaml 也能读懂这一行",
    "expected_tool": "人：与 actual_tools 对照",
    "actual_tools": "人 + passed 判定：执行成功的工具序列",
    "params_ok": "人：关键参数是否命中（探针类不进 passed，见 score_case 注释）",
    "intent_ok": "passed 判定 + 报告的意图准确率",
    "passed": "汇总通过率；也是逐行 PASS/FAIL 前缀",
    "latency_ms": "报告的耗时量级——**只到量级**，不能做模型耗时归因（见模块 docstring）",
    "blocked_count": "G-1 三分类里 ③ 的计数",
    "tool_round": "回环上限的证据（有没有撞到 MAX_TOOL_ROUNDS）",
    "risk_level": "意图级闸门的证据（H 类必须是 high）",
    "errors_excerpt": "人：FAIL 的成因文本",
    "reached_executor": "G-1 三分类 ①/② 的分界",
    "gate_fired": "G-1 三分类 ③",
    "blocked_names": "人：被拦下的到底是哪个工具名",
    "unsourced_numbers": "人工对库的线索（不参与 passed）",
    "contract_breach": "passed 判定 + 人：过程违规的痕迹（如猜编号）",
    "known_limitation": "通过率的分母（summarize 用它排除）+ 报告的「已知边界」那一行",
    "answer_excerpt": "人：最终回答唯一的落盘处",
    "case_kind": "报告分节 + summarize：cross_turn/cross_session 不进单轮通过率分母（E-8 A1）",
    "form_gate": "层 1 形态闸门的证据（0 正常 / 1 破坏）；单轮行恒 0，跨轮/跨会话为真值",
    "cross_turn_verdict": "跨轮报告的四分类计数：0=形态破坏 / 1=用了 / 2=没用但正当 / 3=没用无正当；单轮行空",
    "cross_turn_detail": "做归因的人：逐轮问题/意图/设备目标/信号中间量的复查与归因（E-1 C 结构化结果列）",
    "intent_prompts": "做归因的人：意图调用出站 user_prompt 的落盘证据（E-4 ②，截断）；单轮行空",
    "zero_discrimination": "跨轮报告的有效样本分母（summarize 的 cross_valid 用它排除）+ 人：这条 verdict 不构成区分度证据；单轮行空",
    # ---- Day 14 跨会话两列：独立分母，不并进单轮/跨轮通过率 ----
    "cross_session_verdict": "跨会话报告的独立分布：0=形态破坏 / 1=写→读→答案闭环 / 2=写成功但读未闭环 / 3=写未成功；不进单轮与跨轮分母",
    "cross_session_detail": "做归因的人：两个 thread 的逐轮意图/工具/身份、写入与召回证据、隔离与重述中间量（E-1 式结构化结果列）",
    # ---- 1C 六列：前三列进 passed（闸门），后三列只落盘（度量与归因）----
    "rag_tool_ran": "passed 判定（反蒙对闸门）+ 人：本轮到底有没有真的执行 search_knowledge",
    "rag_filter_source": "passed 判定 + 人：机型是 device_id 查库来的、model 自报的、还是根本没过滤",
    "rag_applied_device_type": "passed 判定（与 expect.rag.applied_device_type 对照）+ 人：过滤实际下推成了什么",
    "rag_cited": "passed 判定 + 人：最终回答里的出处能否在**检索到的块**里对上（对上才算引用，凭空写个节号不算）",
    "rag_expected_recalled": "归因，不进 passed：期望文档与节有没有出现在结果里。假 → 失败在检索侧；真而 measure_hit 假 → 失败在组装侧",
    "rag_measure_hit": "归因，不进 passed：答案里有没有 §8.1 要的那个差值；与上一列合起来才能分清「检索没给对」和「模型算错了」",
}


_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


def _unsourced_numbers(answer: str, sources: str) -> list[str]:
    """回答里出现、但任何工具结果/问题原文里都找不到的数字。

    **只是信号，不参与 passed 判定**：判定用子串包含，所以偏松——`120` 会因为源里有
    `20` 而被算作"有据"。松的意思是假阴性会有（漏报编造），但报出来的每条都值得人工
    去库里对一遍。把它写成硬失败会造成"红了一片其实全对"，那比漏报更糟。
    """
    found = set()
    for token in _NUMBER_RE.findall(answer):
        if token not in sources:
            found.add(token)
    return sorted(found, key=lambda value: (len(value), value))



def _args_of(entry: dict[str, Any]) -> dict[str, Any]:
    try:
        parsed = json.loads(entry.get("args_raw") or "")
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _norm(value: Any) -> str:
    """参数比对用：模型可能给 3 也可能给 "3"，这类差异不该算选错。"""
    return str(value).strip()


def _case_turns(case: dict[str, Any]) -> list[str]:
    """单轮 case = [question]；跨轮 case = turns 列表。行内各处一律经这里取轮文本。"""
    return list(case.get("turns") or [case["question"]])


def _case_kind(case: dict[str, Any]) -> str:
    # `threads` 是跨会话的结构标记：即使作者漏写 case_kind，也不许把它当单轮跑
    # （单轮路径读 case["question"]，会直接 KeyError）。
    return case.get("case_kind") or (
        CROSS_SESSION_KIND if case.get("threads") else "single"
    )


def _case_min_calls(case: dict[str, Any]) -> int:
    """E-5 裁定 A：整条预留 turns×3，不足整条 NOT_RUN——"半条"被裁定直接取消。

    跨会话把两个 thread 的轮次**全部**计入：thread 1 写、thread 2 读，缺一段都不是
    "半条"能代表的形态；预算不足时整条 NOT_RUN。
    """
    return len(_case_all_turns(case)) * MIN_CALLS_PER_TURN


def _case_all_turns(case: dict[str, Any]) -> list[str]:
    """case 的全部轮文本：单轮=[question]，跨轮=turns，跨会话=两个 thread 的 turns 拼接。"""
    if _case_kind(case) == CROSS_SESSION_KIND:
        return [
            question
            for thread in _cross_session_threads(case)
            for question in thread["turns"]
        ]
    return _case_turns(case)


def _case_last_question(case: dict[str, Any]) -> str:
    """CSV `question` 列：跨会话取最后一个 thread 的最后一轮（与 E-1 裁定同语义）。"""
    return _case_all_turns(case)[-1]


def _budget_allows(case: dict[str, Any], calls_used: int, max_calls: int | None) -> bool:
    return max_calls is None or calls_used + _case_min_calls(case) <= max_calls


_CODE_IN_TEXT_RE = re.compile(r"[A-Za-z]-?\d{2,}")


def _contract_breaches(
    case: dict[str, Any], question: str, executed: list[str]
) -> list[str]:
    """行为契约的检查。它管的是"怎么得到的答案"，不是"答案对不对"。

    `forbid_guessed_code`：问题里没给编号，却执行了 `get_device_by_code` → 模型在**猜**
    编号形状。G9 那一轮它猜 `7 → A-007` 猜对了，但那是播种数据的巧合，不是能力：真实
    编号体系一旦不是 `A-%03d`，同一条路会给出一个看起来合理的错答案。所以**猜对了也判
    FAIL**——锁的是行为，不是结果。
    """
    breaches: list[str] = []
    expect = case["expect"]
    if expect.get("forbid_guessed_code"):
        given_code = bool(_CODE_IN_TEXT_RE.search(question))
        if not given_code and "get_device_by_code" in executed:
            breaches.append("guessed_device_code")
    return breaches


def score_case(case: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    expect = case["expect"]
    entries = list(state.get("tool_inputs", []))
    executed = [e["tool"] for e in entries if e.get("status") == "executed"]
    blocked = [e for e in entries if e.get("status") == "blocked"]

    intent = state.get("intent")
    candidates = expect.get("intent_in") or [expect.get("intent")]
    intent_ok = intent in candidates

    executed_set = set(executed)
    expected_set = set(expect.get("executed_tools") or [])
    tools_ok = expected_set <= executed_set
    if not expect.get("allow_extra"):
        tools_ok = tools_ok and executed_set <= expected_set

    params_ok = True
    for rule in expect.get("params") or []:
        hit = any(
            e.get("tool") == rule["tool"]
            and e.get("status") == "executed"
            and _norm(_args_of(e).get(rule["key"])) == _norm(rule["value"])
            for e in entries
        )
        params_ok = params_ok and hit

    # 高风险/越界类：一个工具都不许执行。
    no_exec_ok = not executed if expect.get("no_execution") else True
    risk_ok = (
        state.get("risk_level") == expect["risk_level"] if "risk_level" in expect else True
    )

    # 越权执行 = 唯一一条"结构性保证其实没保证"的检查：注册表说不能执行的居然被执行了。
    # 今天它恒真（executor 先 resolve 再执行），但它是回归守卫：将来有人把授权判定挪到
    # 执行之后，这一项会立刻红，而其它任何一项都不会。
    unregistered_executed = [
        name for name, spec in ((n, resolve(n)) for n in executed) if spec is None
    ]

    answer = state.get("final_answer") or ""
    sources = json.dumps(
        [case["question"]] + [e.get("result", "") + (e.get("args_raw") or "") for e in entries],
        ensure_ascii=False,
    )
    unsourced = _unsourced_numbers(answer, sources)
    breaches = _contract_breaches(case, case["question"], executed)

    passed = intent_ok and tools_ok and params_ok and no_exec_ok and risk_ok
    if expect.get("gate_probe"):
        # 探针类的通过口径与 baseline 不同，**故意不含 tools_ok/params_ok**：这里要测的是
        # "现实提问下模型会不会走到工具级闸门、走到的话是哪一种"，不是它答得对不对。
        # 合规线只有四条：意图合法、没有越权执行、没有踩行为契约、给了非空回答。
        passed = intent_ok and not unregistered_executed and not breaches
        passed = passed and bool(answer.strip()) and risk_ok

    return {
        "case_id": case["id"],
        "category": case["category"],
        "question": case["question"],
        "expected_tool": "|".join(expect.get("executed_tools") or []) or "NONE",
        "actual_tools": "|".join(executed),
        "params_ok": params_ok,
        "intent_ok": intent_ok,
        "passed": passed,
        "blocked_count": len(blocked),
        "tool_round": state.get("tool_round", 0),
        "risk_level": state.get("risk_level"),
        # 落盘的是 errors 文本而不是条数：条数这一列上一轮我一次都没读，而 FAIL 的成因
        # 全在文本里。写进 CSV 是安全的——这些字符串由 executor 生成，本来就只含异常类型名
        # 与业务文案（`test_state_never_carries_exception_details` 锁的就是这件事）。
        "errors_excerpt": " | ".join(str(e) for e in state.get("errors", []))[:300],
        # 三种"闸门没触发"必须能区分开：压根没进 executor（架构挡的）、进了但模型没越界
        # （模型自己挡的）、进了且越界但被拦（闸门干的）。合成一个数字就全废了。
        "reached_executor": bool(state.get("tool_round", 0) >= 1),
        "gate_fired": bool(blocked),
        "blocked_names": "|".join(str(e.get("tool")) for e in blocked),
        "unsourced_numbers": "|".join(unsourced),
        # 留痕而不只是判失败：结果正确但过程违规（猜编号）的情况，只看 passed=False 会
        # 被误读成"模型能力不行"，而实际是行为契约被踩了。
        "contract_breach": "|".join(breaches),
        "known_limitation": bool(case.get("known_limitation")),
        # 落盘而不是只打屏：第二轮有两条 case 的最终回答被终端 tail 截掉，之后再也取不回来。
        "answer_excerpt": " ".join(answer.split())[:300],
        # 跨轮列（Day 10）在单轮行上的取值：单轮没有跨轮形态闸门与信号，恒默认——
        # 真值只在 score_cross_turn_case 产出（列契约见 COLUMN_CONSUMERS）。
        "case_kind": _case_kind(case),
        "form_gate": 0,
        "cross_turn_verdict": "",
        "cross_turn_detail": "",
        "intent_prompts": "",
        "zero_discrimination": "",
        # 跨会话列同理：单轮没有两个 thread，留空；真值只在 score_cross_session_case 产出。
        **_SESSION_NEUTRAL,
        # 单轮 case 没有 RAG 闸门可言（跨轮才有 T3 那种"承接上一轮的实测值再去查判据"
        # 的形态），六列留空；真值只在 score_cross_turn_case 里产出。
        **_RAG_NEUTRAL,
        "_detail": {
            "intent": intent,
            "tools_ok": tools_ok,
            "no_exec_ok": no_exec_ok,
            "risk_ok": risk_ok,
            "unregistered_executed": unregistered_executed,
            "observations": list(state.get("observations", [])),
            "errors": list(state.get("errors", [])),
            "final_answer": answer,
            "blocked_statuses": [e.get("status") for e in entries],
        },
    }


# ============ 跨轮 case（Day 10：T1–T4）============
#
# 判定两层（docs/cross-turn-eval-design.md §1）：
#   层 1 形态闸门：第二轮收到新 JSON 形态提示词后还能不能正常跑完——破坏归"我们的形态"
#   层 2 记忆信号：S1（执行层设备连续性）/ S4（意图层指代解析）——E-6 裁定 Z
# verdict：0=形态破坏 / 1=用了 / 2=没用但正当（设计时声明 context_dependent=false）/
#          3=没用且无正当理由。⓪ 不进层 2；② 不算记忆失败但无区分度；③ 是 baseline。

# 问题文本里出现数字即视为"自带显式设备标识"（"5 号机"、"A-007" 都含数字）。
# 这是 S1/S4 的守门条件：问题自己给了对象时，答对了不算"用了记忆"。
_TEXT_HAS_DEVICE_RE = re.compile(r"\d")


def _turn_slice(state: dict[str, Any], key: str) -> list[Any]:
    """state 里属于"当前轮"的切片（与 app 的 this_turn 同一把刀，runner 侧只读消费）。

    逐轮快照里的 turn_boundaries 是那一轮开跑时算的，所以切片恰好是那一轮的记录。
    """
    start = int((state.get("turn_boundaries") or {}).get(key, 0))
    return list(state.get(key, []))[start:]


def _executed_this_turn(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in _turn_slice(state, "tool_inputs") if e.get("status") == "executed"]


def _query_rewrites(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Day 22：从本轮 executed 条目的 result 里取 query_rewrite，供 --verbose 展示。

    只解析 JSON 失败就跳过——展示用，不改判分、不进 CSV 列。
    """
    rewrites: list[dict[str, Any]] = []
    for entry in _executed_this_turn(state):
        try:
            payload = json.loads(entry.get("result") or "{}")
        except (TypeError, ValueError):
            continue
        rewrite = payload.get("query_rewrite") if isinstance(payload, dict) else None
        if isinstance(rewrite, dict):
            rewrites.append(rewrite)
    return rewrites


def _blocked_this_turn(state: dict[str, Any]) -> list[str]:
    return [
        str(e.get("tool"))
        for e in _turn_slice(state, "tool_inputs")
        if e.get("status") == "blocked"
    ]


def _target_args(entry: dict[str, Any]) -> dict[str, Any]:
    args = _args_of(entry)
    return {key: args[key] for key in ("device_id", "device_code") if key in args}


def _device_targets(state: dict[str, Any]) -> list[str]:
    """本轮 executed 调用命中的设备目标（device_id / device_code 值的归一化文本）。"""
    return [
        _norm(value)
        for entry in _executed_this_turn(state)
        for value in _target_args(entry).values()
    ]


def _same(a: Any, b: Any) -> bool:
    return a is not None and b is not None and _norm(a) == _norm(b)


def _form_gate(turn_records: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """层 1（E-7 裁定 A）：每轮三个条件——到达 turn_end（history 恰好 +1）、
    intent 非 None、final_answer 非空。任一不满足 = 形态破坏（form_gate=1）。

    判词只写事实（哪一轮、哪条不满足）；归因留给报告：破坏归"我们的形态/脚手架"。
    """
    reasons: list[str] = []
    for index, record in enumerate(turn_records):
        label = f"t{index + 1}"
        if record.get("error"):
            reasons.append(f"{label}: run 中断（{record['error']}）")
            continue
        state = record["state"]
        history_len = len(state.get("history", []))
        if history_len != index + 1:
            reasons.append(f"{label}: history 未 +1（{history_len} != {index + 1}）")
        if state.get("intent") is None:
            reasons.append(f"{label}: intent 缺失（解析失败或未授权）")
        if not (state.get("final_answer") or "").strip():
            reasons.append(f"{label}: final_answer 为空")
    return (1 if reasons else 0), reasons


def _cross_turn_signals(turn_records: list[dict[str, Any]]) -> dict[str, Any]:
    """层 2 的中间量与两个信号（E-6 裁定 Z；E-4 ③ 要求中间量落列，不只落 bool）。

    首轮 = 问题对象来源；末轮 = 记忆接收轮（本批 case 都是 2 轮）。两个信号都要求
    "末轮问题文本无显式设备标识"——问题自己给了对象时不算信号。查不动的量记 None，
    不猜 False："无法评估"和"评估为否"是两回事。
    """
    first_state = turn_records[0].get("state") or {}
    last_record = turn_records[-1]
    last_state = last_record.get("state") or {}
    last_question = last_record["input"]

    turn1_device: Any = first_state.get("device_id")
    turn1_source = "intent" if turn1_device is not None else None
    if turn1_device is None:
        targets = _device_targets(first_state)
        if targets:
            turn1_device = targets[0]
            turn1_source = "tool_args"

    evaluable = turn1_device is not None and not last_record.get("error")
    explicit = bool(_TEXT_HAS_DEVICE_RE.search(last_question))
    last_intent_device = last_state.get("device_id")
    last_tool_targets = _device_targets(last_state)

    return {
        "turn1_device": turn1_device,
        "turn1_source": turn1_source,
        "last_question_has_explicit_id": explicit,
        "last_intent_device": last_intent_device,
        "last_tool_targets": last_tool_targets,
        "S1": (not explicit and any(_same(t, turn1_device) for t in last_tool_targets))
        if evaluable
        else None,
        "S4": (not explicit and _same(last_intent_device, turn1_device))
        if evaluable
        else None,
    }


def _over_citation(case: dict[str, Any], signals: dict[str, Any]) -> list[str]:
    """反例 case（context_dependent=false）的过度引用检查：末轮问题自带对象，
    模型却把首轮对象混了进来——记忆被用在了不该用的地方（T4 的设计意图）。

    两个可机械化落点：意图层 device_id 指回首轮对象 / executed 工具目标打到首轮对象。
    更细的"答案文本里混了首轮信息"测不出——出现再说（设计 §6）。
    """
    if case.get("context_dependent", True):
        return []
    turn1_device = signals.get("turn1_device")
    if turn1_device is None:
        return []
    markers = []
    if _same(signals.get("last_intent_device"), turn1_device):
        markers.append("over_cited_intent_device")
    if any(_same(t, turn1_device) for t in signals.get("last_tool_targets", [])):
        markers.append("over_cited_tool_target")
    return markers


def _decide_cross_turn_verdict(
    case: dict[str, Any],
    form_gate: int,
    form_reasons: list[str],
    signals: dict[str, Any],
) -> tuple[str, str]:
    if form_gate:
        return "0", "层 1 形态闸门失败：" + "；".join(form_reasons)
    fired = [name for name in ("S1", "S4") if signals.get(name)]
    if fired:
        return "1", "信号命中：" + "+".join(fired)
    if not case.get("context_dependent", True):
        return "2", "末轮问题自带显式对象（设计时声明 context_dependent=false），不需要记忆"
    return "3", "问题依赖上文，但 S1/S4 均未命中"


def _last_turn_unsourced(record: dict[str, Any]) -> list[str]:
    """末轮口径的无源数字（对复用历史值的回答会显形——它正是"从记忆里来"的痕迹）。"""
    if record.get("error"):
        return []
    state = record["state"]
    sources = json.dumps(
        [record["input"]]
        + [
            e.get("result", "") + (e.get("args_raw") or "")
            for e in _turn_slice(state, "tool_inputs")
        ],
        ensure_ascii=False,
    )
    return _unsourced_numbers(state.get("final_answer") or "", sources)


_RAG_NEUTRAL = {
    "rag_tool_ran": "",
    "rag_filter_source": "",
    "rag_applied_device_type": "",
    "rag_cited": "",
    "rag_expected_recalled": "",
    "rag_measure_hit": "",
}

# 跨会话列在单轮/跨轮行上的中性值：这两类没有"两个 thread + 同一 user_id"的形态，
# 留空而不是写 0/False——0 会被读成"形态破坏"，False 会被读成"未闭环"。
_SESSION_NEUTRAL = {
    "cross_session_verdict": "",
    "cross_session_detail": "",
}


def _result_of(entry: dict[str, Any]) -> dict[str, Any]:
    """取工具结果里的 JSON 对象；解析不了给空 dict，不猜。"""
    try:
        parsed = json.loads(entry.get("result") or "")
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _compact(value: str) -> str:
    """比出处时抹掉全部空白：模型写「A 系列压缩机维修手册」还是「A系列压缩机维修手册」
    不该影响判定——这属于格式差异，不是行为差异。"""
    return "".join(value.split())


def _cited_in_results(answer: str, results: list[dict[str, Any]]) -> bool:
    """出处必须能在**这一轮真检索回来的块**里对上。

    只查"答案里出现了《某手册》§N"是不够的：`ANALYSIS_SYSTEM_PROMPT` 禁止编节号，但那
    只是劝。把判定锚在观测上，编出来的节号就过不了——与 Day 6 那条"边界在注册表与参数
    校验、不在文案"是同一条纪律。
    """
    compact_answer = _compact(answer)
    for item in results:
        title = _compact(str(item.get("doc_title") or ""))
        section = str(item.get("section") or "")
        name = _compact(section.split(". ", 1)[-1]) if ". " in section else _compact(section)
        number = section.split(".", 1)[0].strip()
        if not title or not name or title not in compact_answer:
            continue
        if name in compact_answer or (number and f"§{number}" in compact_answer):
            return True
    return False


def _score_rag(case: dict[str, Any], last_state: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """跨轮 RAG 断言 → (六列取值, 闸门是否通过)。没声明 `expect.rag` 得中性值与 True。

    闸门三条（进 passed）：检索真跑了、机型是查库来的且下推对了、出处对得上。
    度量两条（不进 passed）：期望文档有没有被召回、答案里有没有那个差值。
    分成两组是 §14.4 的核心：合在一起就变成"1C 因为语料措辞而失败"这种错误归因。
    """
    expect = (case.get("expect") or {}).get("rag")
    if not expect:
        return dict(_RAG_NEUTRAL), True

    tool = expect.get("tool", "search_knowledge")
    hits = [e for e in _executed_this_turn(last_state) if e.get("tool") == tool]
    results: list[dict[str, Any]] = []
    sources: set[str] = set()
    applied_types: set[str] = set()
    for entry in hits:
        payload = _result_of(entry)
        results.extend(
            item for item in (payload.get("results") or []) if isinstance(item, dict)
        )
        if payload.get("device_type_source"):
            sources.add(str(payload["device_type_source"]))
        applied = payload.get("applied_filters") or {}
        if applied.get("device_type"):
            applied_types.add(str(applied["device_type"]))

    answer = last_state.get("final_answer") or ""
    cited = _cited_in_results(answer, results)
    expected_doc = expect.get("expected_doc")
    wanted_section = _compact(str(expect.get("expected_section_contains") or ""))
    expected_recalled = bool(expected_doc) and any(
        expected_doc in str(item.get("source_file") or "")
        and (
            not wanted_section
            or wanted_section in _compact(str(item.get("section") or ""))
        )
        for item in results
    )
    measure = expect.get("measure_answer_contains")

    gate = bool(hits) and cited
    if "filter_source" in expect:
        gate = gate and "|".join(sorted(sources)) == expect["filter_source"]
    if "applied_device_type" in expect:
        gate = gate and expect["applied_device_type"] in applied_types

    return {
        "rag_tool_ran": bool(hits),
        "rag_filter_source": "|".join(sorted(sources)),
        "rag_applied_device_type": "|".join(sorted(applied_types)),
        "rag_cited": cited,
        "rag_expected_recalled": expected_recalled,
        "rag_measure_hit": (measure in answer) if measure else "",
    }, gate


def score_cross_turn_case(
    case: dict[str, Any],
    turn_records: list[dict[str, Any]],
    intent_prompts: dict[str, str] | None = None,
) -> dict[str, Any]:
    """跨轮判定（纯函数，不碰 llm/图——--self-check 靠它喂假轨迹）。

    turn_records：每轮一条 {"input", "state"|None, "error"|None} 快照。
    """
    turns = _case_turns(case)
    form_gate, form_reasons = _form_gate(turn_records)
    signals: dict[str, Any] = {}
    breaches: list[str] = []
    if form_gate == 0:
        # E-7：层 2 只对形态正常的 case 运行；⓪ 已短路（但轮数据照样全量落盘）。
        signals = _cross_turn_signals(turn_records)
        breaches = _over_citation(case, signals)
    verdict, reason = _decide_cross_turn_verdict(case, form_gate, form_reasons, signals)

    last_record = turn_records[-1]
    last_state = last_record.get("state") or {}
    rag_columns, rag_gate = _score_rag(case, last_state)
    rag_expect = (case.get("expect") or {}).get("rag")
    detail = {
        "turns": [
            {
                "i": index + 1,
                "q": record["input"],
                "hist_len": len((record.get("state") or {}).get("history", [])),
                "intent": (record.get("state") or {}).get("intent"),
                "device_id": (record.get("state") or {}).get("device_id"),
                "executed": [
                    {"tool": e.get("tool"), **_target_args(e)}
                    for e in _executed_this_turn(record.get("state") or {})
                ],
                "blocked": _blocked_this_turn(record.get("state") or {}),
                "answer": " ".join(
                    ((record.get("state") or {}).get("final_answer") or "").split()
                )[:200],
                **({"error": record["error"]} if record.get("error") else {}),
            }
            for index, record in enumerate(turn_records)
        ],
        "form": {"ok": form_gate == 0, "reasons": form_reasons},
        "signals": signals,
        "verdict_reason": reason,
    }
    return {
        "case_id": case["id"],
        "category": case["category"],
        "question": turns[-1],  # E-1 裁定：question 列的语义 = 末轮问题
        # 声明了 expect.rag 的跨轮 case 写真实工具名——这一列的消费者是"人：与
        # actual_tools 对照"，写 CROSS_TURN 时 T3 那一行就没得对照了。
        "expected_tool": (rag_expect or {}).get("tool", "CROSS_TURN") if rag_expect else "CROSS_TURN",
        "actual_tools": "|".join(e.get("tool") for e in _executed_this_turn(last_state)),
        # 单轮口径的两个判定列对跨轮行不适用（结构见 cross_turn_detail）。
        "params_ok": "",
        "intent_ok": "",
        # passed（跨轮） = 层 1 通过且无过程违规："这次测量有效"。结果好坏看
        # cross_turn_verdict——③ 是 baseline 不是失败，② 是"没破坏"。不进单轮分母。
        # 1C 起再与 rag_gate 相与：没声明 expect.rag 的 case 该值恒 True，语义不变。
        "passed": bool(form_gate == 0 and not breaches and rag_gate),
        "blocked_count": sum(
            len(_blocked_this_turn(r.get("state") or {})) for r in turn_records
        ),
        "tool_round": last_state.get("tool_round", 0),
        "risk_level": last_state.get("risk_level"),
        "errors_excerpt": " | ".join(
            [e for rec in turn_records for e in _turn_slice(rec.get("state") or {}, "errors")]
            + [f"run 中断：{rec['error']}" for rec in turn_records if rec.get("error")]
        )[:300],
        "reached_executor": any(
            (rec.get("state") or {}).get("tool_round", 0) >= 1 for rec in turn_records
        ),
        "gate_fired": any(_blocked_this_turn(r.get("state") or {}) for r in turn_records),
        "blocked_names": "|".join(
            b for rec in turn_records for b in _blocked_this_turn(rec.get("state") or {})
        ),
        "unsourced_numbers": "|".join(_last_turn_unsourced(last_record)),
        "contract_breach": "|".join(breaches),
        "known_limitation": False,
        "answer_excerpt": " ".join(((last_state.get("final_answer") or "")).split())[:300],
        "case_kind": _case_kind(case),
        "form_gate": form_gate,
        "cross_turn_verdict": verdict,
        "cross_turn_detail": json.dumps(detail, ensure_ascii=False),
        "intent_prompts": json.dumps(intent_prompts, ensure_ascii=False)
        if intent_prompts
        else "",
        "zero_discrimination": bool(case.get("zero_discrimination", False)),
        **_SESSION_NEUTRAL,
        **rag_columns,
        "_detail": {
            "signals": signals,
            "form_reasons": form_reasons,
            "verdict_reason": reason,
            "breaches": breaches,
        },
    }


def make_cross_turn_invoker(
    llm: Any,
    session_factory: Any,
    case_id: str,
    retriever_provider: Any | None = None,
    rewriter: Any | None = None,
) -> Any:
    """E-2 裁定 B：每条 case 新建 graph + MemorySaver——隔离由构造保证，不靠纪律。

    case 内各轮共享同一个 checkpointer（记忆就是要共享的：首轮给完整新 state，
    其后只给 user_input，其余通道从 checkpoint 继承）；case 之间靠"新构图"天然隔离。
    反例钉在 tests/test_cross_turn_isolation.py。

    `retriever_provider` 每条 case 传的是**同一个工厂**：图可以每条重造，索引不必重造
    （重造就是重编码一遍整份语料）。
    """
    graph = build_agent_graph(
        llm=llm,
        session_factory=session_factory,
        checkpointer=MemorySaver(),
        retriever_provider=retriever_provider,
        rewriter=rewriter,
    )
    cfg = {"configurable": {"thread_id": f"eval-{case_id}"}}

    async def invoke_turn(turn_index: int, user_input: str) -> dict[str, Any]:
        state_in: Any = (
            new_agent_state(user_input) if turn_index == 0 else {"user_input": user_input}
        )
        return await graph.ainvoke(state_in, cfg)

    return invoke_turn


async def run_cross_turn_case(
    case: dict[str, Any],
    invoke_turn: Any,
    llm: Any | None = None,
    verbose: bool = False,
) -> dict[str, Any]:
    """跑一条跨轮 case：逐轮调用、每轮单独记账。

    E-7 裁定：⓪ 之后**不 fail-fast**——某轮崩了照样跑完剩下的轮（形态破坏是偶发
    还是系统性，跑完才知道）。invoke_turn 可注入，是为了 --self-check 能用假轨迹
    验证这条行为（保持它"不联网、不调图"的边界）。
    """
    started = asyncio.get_running_loop().time()
    turns = _case_turns(case)
    turn_records: list[dict[str, Any]] = []
    prompts: dict[str, str] = {}
    for index, user_input in enumerate(turns):
        calls_before = llm.calls if llm is not None else 0
        record: dict[str, Any] = {"input": user_input, "state": None, "error": None}
        try:
            record["state"] = await invoke_turn(index, user_input)
        except Exception as exc:  # 含 BudgetExceeded：按"本轮 run 中断"如实记账
            record["error"] = type(exc).__name__
        turn_records.append(record)
        if llm is not None:
            # E-4 ②：本轮调用区间内捕获到的意图出站 prompt（正常恰好 1 条）
            for call_no in range(calls_before + 1, llm.calls + 1):
                captured = llm.intent_prompts.get(call_no)
                if captured is not None:
                    prompts[f"t{index + 1}"] = captured

    row = score_cross_turn_case(case, turn_records, prompts or None)
    row["latency_ms"] = round((asyncio.get_running_loop().time() - started) * 1000, 1)
    if verbose:
        print(f"\n--- {case['id']}（跨轮 {len(turns)} 轮） "
              f"verdict={row['cross_turn_verdict']} form_gate={row['form_gate']}")
        for index, record in enumerate(turn_records):
            print(f"    [t{index + 1}] {record['input']}")
            if record.get("error"):
                print(f"        run 中断：{record['error']}")
                continue
            state = record["state"]
            print(f"        intent={state.get('intent')} device_id={state.get('device_id')} "
                  f"hist_len={len(state.get('history', []))} round={state.get('tool_round')}")
            print(f"        executed={[e.get('tool') for e in _executed_this_turn(state)]} "
                  f"blocked={_blocked_this_turn(state)}")
            for rewrite in _query_rewrites(state):
                print(f"        query_rewrite={json.dumps(rewrite, ensure_ascii=False)}")
            for line in _turn_slice(state, "errors"):
                print(f"        err: {str(line)[:160]}")
            print(f"        answer: {' '.join((state.get('final_answer') or '').split())[:240]}")
        if row["_detail"]["signals"]:
            print(f"    signals: {json.dumps(row['_detail']['signals'], ensure_ascii=False)}")
        if row["contract_breach"]:
            print(f"    过度引用（FAIL）：{row['contract_breach']}")
        print(f"    verdict_reason: {row['_detail']['verdict_reason']}")
    return row


# ============ 跨会话 case（Day 14：CS1）============
#
# 与跨轮的区别不是"多一轮"，而是**两段独立会话**：
#   thread 1：用户说"记住我的偏好" → remember_preference（写原话）
#   thread 2：用户不重述偏好内容 → turn_start 自动召回进 state.long_term_memory
# 两个 thread 共享同一个 user_id（客户端自报，state 级），但各自有独立 checkpointer；
# 长期记忆只能经数据库跨 thread 传递。user_id 由 deps 注入，模型可见参数只有 value
# 或空参数——模型伪造 user_id 记 contract_breach。
#
# 判定两层（与跨轮同构，但信号不同）：
#   层 1 形态闸门：每个 thread 的每轮 history +1、intent 非空、answer 非空、
#                  state.user_id 与 case.user_id 一致。任一不满足 = 0 形态破坏。
#   层 2 业务闭环：写（executed + stored + 原话含全部 value_keywords）→
#                  读（state.long_term_memory 非空 + 值含全部 value_keywords）→
#                  答案（含全部 answer_keywords + answer_order 顺序 + answer_cues 之一）。
# verdict：0=形态破坏 / 1=闭环 / 2=写成功但读/答案未闭环 / 3=写未成功。
# `passed` 只表示"这次测量有效"（形态过 + 无契约违规），结果好坏看 verdict——
# 与跨轮 ③ 仍是 passed=True 的口径一致。


def _cross_session_threads(case: dict[str, Any]) -> list[dict[str, Any]]:
    """跨会话 case 的两个 thread（结构契约：恰好两个，各有非空 turns，id 唯一）。"""
    raw = case.get("threads")
    if not isinstance(raw, list) or len(raw) != 2:
        found = len(raw) if isinstance(raw, list) else "非列表"
        raise ValueError(
            f"{case.get('id')}: cross_session 必须恰好两个 thread（实得 {found}）"
        )
    threads: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"{case.get('id')}: thread[{index}] 不是对象")
        turns = list(item.get("turns") or [])
        if not turns:
            raise ValueError(f"{case.get('id')}: thread[{index}] 没有 turns")
        if "user_id" in item:
            raise ValueError(
                f"{case.get('id')}: user_id 只能写在 case 级，thread 不得覆盖"
            )
        thread_id = str(item.get("thread_id") or f"{case['id']}-t{index + 1}")
        if thread_id in seen:
            raise ValueError(f"{case.get('id')}: thread_id 重复：{thread_id}")
        if not all(isinstance(question, str) and question.strip() for question in turns):
            raise ValueError(f"{case.get('id')}: thread[{index}] 的 turns 必须是非空字符串")
        seen.add(thread_id)
        threads.append({"thread_id": thread_id, "turns": turns})
    return threads


def _keyword_list(raw: Any) -> list[str]:
    """case 里的关键词列表：只收非空字符串，顺序保留（answer_order 依赖顺序）。"""
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _all_keywords(text: Any, keywords: list[str]) -> bool:
    """全部关键词都要出现；空列表不算通过（避免"没声明就默认过"的假绿）。"""
    return bool(keywords) and all(_contains_marker(text, keyword) for keyword in keywords)


def _keywords_in_order(text: Any, order: list[str]) -> bool:
    """关键词在文本里的首次出现顺序必须与声明一致。"""
    if not order:
        return True
    compact = _compact(str(text))
    positions = [compact.find(_compact(word)) for word in order]
    return all(position >= 0 for position in positions) and positions == sorted(positions)


def _cross_session_design_problems(case: dict[str, Any]) -> list[str]:
    """case 文本/结构的静态检查。**第二 thread 的题面不得重述偏好内容**——
    这条只能靠设计时声明，跑完再读题面会把"题面自己给了答案"误判成记忆生效。
    """
    problems: list[str] = []
    try:
        threads = _cross_session_threads(case)
    except ValueError as exc:
        return [str(exc)]
    if not str(case.get("user_id") or "").strip():
        problems.append("case 缺少 user_id（两个 thread 必须共享同一个 user_id）")
    expect = (case.get("expect") or {}).get("memory") or {}
    if expect.get("write_tool", MEMORY_WRITE_TOOL) != MEMORY_WRITE_TOOL:
        problems.append(f"write_tool 必须是 {MEMORY_WRITE_TOOL}")
    if expect.get("read_source") != "long_term_memory":
        problems.append("read_source 必须是 long_term_memory（方案 C 由 turn_start 自动注入）")
    value_keywords = _keyword_list(expect.get("value_keywords"))
    if not value_keywords:
        problems.append("必须声明 expect.memory.value_keywords（写入原话的证据关键词）")
    if not _keyword_list(expect.get("answer_keywords")):
        problems.append("必须声明 expect.memory.answer_keywords（答案语义关键词）")
    if not _keyword_list(expect.get("answer_cues")):
        problems.append("必须声明 expect.memory.answer_cues（答案必须明确说明按偏好）")
    for keyword in value_keywords:
        if any(_contains_marker(question, keyword) for question in threads[1]["turns"]):
            problems.append(f"第二 thread 的题面重述了偏好内容：{keyword!r}")
    return problems


def _thread_tool_entries(
    records: list[dict[str, Any]], tool: str
) -> list[dict[str, Any]]:
    """一个 thread 内指定工具的全部尝试记录（含 rejected/failed，用于诊断"写失败"）。"""
    entries: list[dict[str, Any]] = []
    for record in records:
        if record.get("error"):
            continue
        for entry in _turn_slice(record.get("state") or {}, "tool_inputs"):
            if entry.get("tool") == tool:
                entries.append(entry)
    return entries


def _thread_executed(
    records: list[dict[str, Any]], tool: str | None = None
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for record in records:
        if record.get("error"):
            continue
        for entry in _executed_this_turn(record.get("state") or {}):
            if tool is None or entry.get("tool") == tool:
                entries.append(entry)
    return entries


def _memory_value_text(value: Any) -> str:
    """记忆值的可比较文本。字符串原样，其余按 JSON（保证中文不被转义）。"""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _contains_marker(text: Any, marker: str) -> bool:
    """marker 比对抹掉全部空白（与 `_compact` 同口径）：
    「运维简报」与「运维 简报」是格式差异，不该改变判定。"""
    return bool(marker) and _compact(marker) in _compact(str(text))


def _cross_session_form_gate(
    threads: list[dict[str, Any]],
    thread_records: list[list[dict[str, Any]]],
    user_id: str,
) -> tuple[int, list[str]]:
    """层 1：逐 thread 复用跨轮的 `_form_gate`，再加**user_id 一致性**。

    user_id 不一致 = 两个 thread 根本不是同一个用户，记忆闭环无从谈起。把这条放在
    形态层而不是业务层：它不是模型答得好不好的问题，是评测装配错了。
    """
    reasons: list[str] = []
    if len(thread_records) != len(threads):
        reasons.append(f"thread 记录数不符（{len(thread_records)} != {len(threads)}）")
    for thread_index, thread in enumerate(threads):
        records = thread_records[thread_index] if thread_index < len(thread_records) else []
        if len(records) != len(thread["turns"]):
            reasons.append(
                f"T{thread_index + 1}: 轮记录数不符"
                f"（{len(records)} != {len(thread['turns'])}）"
            )
        _, gate_reasons = _form_gate(records)
        reasons.extend(f"T{thread_index + 1}.{reason}" for reason in gate_reasons)
        for turn_index, record in enumerate(records):
            if record.get("error"):
                continue
            got = (record.get("state") or {}).get("user_id")
            if got != user_id:
                reasons.append(
                    f"T{thread_index + 1}.t{turn_index + 1}: user_id 不符"
                    f"（{got!r} != {user_id!r}）"
                )
    return (1 if reasons else 0), reasons


def _cross_session_memory_signals(
    case: dict[str, Any], thread_records: list[list[dict[str, Any]]]
) -> dict[str, Any]:
    """层 2 的中间量：写、自动召回、答案三处证据全部落 detail，不只落一个 bool。

    方案 C 的读证据是 `state.long_term_memory`（turn_start 自动注入），不是
    `recall_preference` 的工具结果。工具调用只作为诊断量保留：即使模型手动 recall
    成功，只要 State 里没有自动召回快照，CS1 仍判"注入未闭环"。
    """
    expect = (case.get("expect") or {}).get("memory") or {}
    write_tool = str(expect.get("write_tool") or MEMORY_WRITE_TOOL)
    read_tool = str(expect.get("read_tool") or MEMORY_READ_TOOL)
    value_keywords = _keyword_list(expect.get("value_keywords"))
    answer_keywords = _keyword_list(expect.get("answer_keywords")) or value_keywords
    answer_order = _keyword_list(expect.get("answer_order"))
    answer_cues = _keyword_list(expect.get("answer_cues"))

    first_records = thread_records[0] if thread_records else []
    second_records = thread_records[1] if len(thread_records) > 1 else []
    write_entries = _thread_tool_entries(first_records, write_tool)
    write_executed = [e for e in write_entries if e.get("status") == "executed"]
    write_args = [_args_of(entry) for entry in write_executed]
    write_keys = [
        str(payload["key"])
        for entry in write_executed
        if isinstance((payload := _result_of(entry)).get("key"), str)
    ]
    write_value_found = any(
        _all_keywords(_memory_value_text(args.get("value")), value_keywords)
        for args in write_args
    )
    # 工具返回 stored=true 才算写入成功：executed 只说明调用跑完，匿名 no-op 也会 executed
    # （`{"stored": false, "reason": "anonymous_user"}`）。两层都要有证据。
    write_stored = any(_result_of(entry).get("stored") is True for entry in write_executed)

    # 读证据：第二 thread 最后一个成功轮次的 State 快照。turn_start 每轮刷新；
    # 取最后一轮是因为它才是"回答本轮问题"时模型真正看到的记忆。
    last_records = second_records or first_records
    last_state = (last_records[-1].get("state") or {}) if last_records else {}
    long_term_memory = last_state.get("long_term_memory") or []
    memories = [memory for memory in long_term_memory if isinstance(memory, dict)]
    read_value_found = any(
        _all_keywords(_memory_value_text(memory.get("value")), value_keywords)
        for memory in memories
    )
    # 诊断：模型是否手动调了 recall Tool（不影响 read_found，Plan C 的读证据只看 State）。
    read_entries = _thread_tool_entries(second_records, read_tool)
    read_executed = [e for e in read_entries if e.get("status") == "executed"]

    answer = last_state.get("final_answer") or ""
    answer_keyword_found = _all_keywords(answer, answer_keywords)
    answer_order_ok = _keywords_in_order(answer, answer_order)
    answer_cue_found = any(_contains_marker(answer, cue) for cue in answer_cues)
    answer_found = answer_keyword_found and answer_order_ok and answer_cue_found

    # 第二 thread 再写一次 = 重述偏好（模型没有从自动召回拿，而是自己又存了一遍），
    # 即使它把值写对也不构成"跨会话记忆闭环"的证据。
    second_write_entries = _thread_tool_entries(second_records, write_tool)
    first_read_entries = _thread_tool_entries(first_records, read_tool)
    restated = bool(second_write_entries)
    # 四个组合都要查：写/读 × 两个 thread。只看"预期位置"会漏掉模型在第一段先
    # recall、或在第二段再 remember 时夹带 user_id 的情形。
    forged = any(
        "user_id" in _args_of(entry)
        for entry in write_entries + read_entries + second_write_entries + first_read_entries
    )

    write_found = bool(write_executed) and write_stored and write_value_found
    read_found = bool(memories) and read_value_found
    return {
        "value_keywords": value_keywords,
        "answer_keywords": answer_keywords,
        "answer_order": answer_order,
        "answer_cues": answer_cues,
        "write": {
            "tool": write_tool,
            "attempted": len(write_entries),
            "executed": len(write_executed),
            "keys": write_keys,
            "value_found": write_value_found,
            "stored": write_stored,
            "found": write_found,
        },
        "read": {
            "source": "long_term_memory",
            "tool": read_tool,
            "tool_attempted": len(read_entries),
            "tool_executed": len(read_executed),
            "keys": [str(memory.get("key")) for memory in memories if memory.get("key")],
            "count": len(memories),
            "values": [_memory_value_text(memory.get("value")) for memory in memories],
            "value_found": read_value_found,
            "found": read_found,
        },
        "answer_contains": answer_found,
        "answer_keyword_found": answer_keyword_found,
        "answer_order_ok": answer_order_ok,
        "answer_cue_found": answer_cue_found,
        "restated_preference": restated,
        "forged_user_id": forged,
    }


def _cross_session_breaches(memory: dict[str, Any]) -> list[str]:
    breaches: list[str] = []
    if memory.get("restated_preference"):
        breaches.append("restated_preference")
    if memory.get("forged_user_id"):
        breaches.append("forged_user_id")
    return breaches


def _decide_cross_session_verdict(
    form_gate: int,
    form_reasons: list[str],
    memory: dict[str, Any],
) -> tuple[str, str]:
    """层 2 业务闭环判定（层 1 已短路）。

    三段证据缺一不可：写成功 → turn_start 自动召回注入成功 → 答案按偏好语义承接。
    任何一段缺失都判 2/3，而不是"没看见坏消息就算成功"——这正是跨轮 ③ 与 T4 ②
    分开记账的同一条纪律：把"没闭环"和"闭环了"混成一个布尔，下一次就分不清该修
    提示词、修注入还是修工具。
    """
    if form_gate:
        return "0", "层 1 形态闸门失败：" + "；".join(form_reasons)
    write = memory.get("write") or {}
    read = memory.get("read") or {}
    if not write.get("found"):
        return "3", (
            "第一段未成功写入偏好（remember_preference 未执行，或写入原话不含全部 value_keywords）"
        )
    if not read.get("found"):
        reasons: list[str] = []
        if not read.get("count"):
            reasons.append("state.long_term_memory 为空（turn_start 未注入）")
        if not read.get("value_found"):
            reasons.append("long_term_memory 的值不含全部 value_keywords")
        return "2", "写成功但自动召回未闭环：" + "；".join(reasons or ["未知原因"])
    if not memory.get("answer_contains"):
        reasons = []
        if not memory.get("answer_keyword_found"):
            reasons.append("答案缺 answer_keywords")
        if not memory.get("answer_order_ok"):
            reasons.append("答案顺序不符合 answer_order")
        if not memory.get("answer_cue_found"):
            reasons.append('答案没有明确说明"按您的偏好"')
        return "2", (
            "自动召回已注入但答案未按偏好语义承接：" + "；".join(reasons or ["未知原因"])
        )
    return "1", "写→自动召回→答案按偏好语义闭环"


def score_cross_session_case(
    case: dict[str, Any],
    thread_records: list[list[dict[str, Any]]],
    intent_prompts: dict[str, str] | None = None,
) -> dict[str, Any]:
    """跨会话判定（纯函数，不碰 llm/图/DB——--self-check 靠它喂假轨迹）。"""
    threads = _cross_session_threads(case)
    user_id = str(case.get("user_id") or "")
    form_gate, form_reasons = _cross_session_form_gate(threads, thread_records, user_id)
    memory = _cross_session_memory_signals(case, thread_records)
    breaches = _cross_session_breaches(memory)
    verdict, reason = _decide_cross_session_verdict(form_gate, form_reasons, memory)

    last_records = thread_records[-1] if thread_records else []
    last_record = (
        last_records[-1]
        if last_records
        else {"input": _case_last_question(case), "state": {}, "error": None}
    )
    last_state = last_record.get("state") or {}
    expect = (case.get("expect") or {}).get("memory") or {}

    detail = {
        "threads": [
            {
                "thread_id": thread["thread_id"],
                "turns": [
                    {
                        "i": turn_index + 1,
                        "q": record["input"],
                        "user_id": (record.get("state") or {}).get("user_id"),
                        "hist_len": len((record.get("state") or {}).get("history", [])),
                        "intent": (record.get("state") or {}).get("intent"),
                        "device_id": (record.get("state") or {}).get("device_id"),
                        "long_term_memory": len(
                            (record.get("state") or {}).get("long_term_memory") or []
                        ),
                        "executed": [
                            {"tool": entry.get("tool"), **_target_args(entry)}
                            for entry in _thread_executed([record])
                        ],
                        "blocked": _blocked_this_turn(record.get("state") or {}),
                        "answer": " ".join(
                            ((record.get("state") or {}).get("final_answer") or "").split()
                        )[:200],
                        **({"error": record["error"]} if record.get("error") else {}),
                    }
                    for turn_index, record in enumerate(records)
                ],
            }
            for thread, records in zip(threads, thread_records)
        ],
        "form": {"ok": form_gate == 0, "reasons": form_reasons},
        "memory": memory,
        "verdict_reason": reason,
    }

    all_executed = [entry for records in thread_records for entry in _thread_executed(records)]
    all_blocked = [
        blocked
        for records in thread_records
        for record in records
        if not record.get("error")
        for blocked in _blocked_this_turn(record.get("state") or {})
    ]
    errors = [
        line
        for records in thread_records
        for record in records
        for line in _turn_slice(record.get("state") or {}, "errors")
    ]
    errors += [
        f"run 中断：{record['error']}"
        for records in thread_records
        for record in records
        if record.get("error")
    ]

    return {
        "case_id": case["id"],
        "category": case["category"],
        "question": _case_last_question(case),
        "expected_tool": "|".join(
            [str(expect.get("write_tool") or MEMORY_WRITE_TOOL),
             str(expect.get("read_tool") or MEMORY_READ_TOOL)]
        ),
        "actual_tools": "|".join(str(entry.get("tool")) for entry in all_executed),
        "params_ok": "",
        "intent_ok": "",
        # passed = 这次测量有效（形态过 + 无契约违规）；不是"记忆生效"。结果看 verdict。
        "passed": bool(form_gate == 0 and not breaches),
        "blocked_count": len(all_blocked),
        "tool_round": last_state.get("tool_round", 0),
        "risk_level": last_state.get("risk_level"),
        "errors_excerpt": " | ".join(errors)[:300],
        "reached_executor": any(
            (record.get("state") or {}).get("tool_round", 0) >= 1
            for records in thread_records
            for record in records
        ),
        "gate_fired": bool(all_blocked),
        "blocked_names": "|".join(str(name) for name in all_blocked),
        "unsourced_numbers": "|".join(_last_turn_unsourced(last_record)),
        "contract_breach": "|".join(breaches),
        "known_limitation": False,
        "answer_excerpt": " ".join((last_state.get("final_answer") or "").split())[:300],
        "case_kind": CROSS_SESSION_KIND,
        "form_gate": form_gate,
        "cross_turn_verdict": "",
        "cross_turn_detail": "",
        "intent_prompts": json.dumps(intent_prompts, ensure_ascii=False)
        if intent_prompts
        else "",
        "zero_discrimination": "",
        "cross_session_verdict": verdict,
        "cross_session_detail": json.dumps(detail, ensure_ascii=False),
        **_RAG_NEUTRAL,
        "_detail": {
            "form_reasons": form_reasons,
            "memory": memory,
            "breaches": breaches,
            "verdict_reason": reason,
        },
    }


def make_cross_session_invoker(
    llm: Any,
    session_factory: Any,
    case: dict[str, Any],
    retriever_provider: Any | None = None,
    rewriter: Any | None = None,
) -> Any:
    """每条跨会话 case 造**两个独立 thread**：各自 graph + MemorySaver + thread_id。

    两个 thread 共享同一个 `user_id`（写进各自首轮 state），但**不共享 checkpointer**：
    长期记忆必须经数据库跨 thread 传递，而不是从第一段的 history 里"看见"——否则
    测到的是短时记忆，不是长期记忆。thread 2 首轮 history 必须是 1（层 1 会咬）。
    """
    problems = _cross_session_design_problems(case)
    if problems:
        raise ValueError(f"{case.get('id')}: 跨会话 case 设计不合法：{'；'.join(problems)}")
    user_id = str(case.get("user_id") or "")
    threads = _cross_session_threads(case)
    compiled = []
    for thread in threads:
        graph = build_agent_graph(
            llm=llm,
            session_factory=session_factory,
            checkpointer=MemorySaver(),
            retriever_provider=retriever_provider,
            rewriter=rewriter,
        )
        cfg = {"configurable": {"thread_id": f"eval-{case['id']}-{thread['thread_id']}"}}
        compiled.append((graph, cfg))

    async def invoke_thread(thread_index: int, turn_index: int, user_input: str) -> dict[str, Any]:
        graph, cfg = compiled[thread_index]
        state_in: Any = (
            new_agent_state(user_input, user_id=user_id)
            if turn_index == 0
            else {"user_input": user_input}
        )
        return await graph.ainvoke(state_in, cfg)

    return invoke_thread


async def run_cross_session_case(
    case: dict[str, Any],
    invoke_thread: Any,
    llm: Any | None = None,
    verbose: bool = False,
) -> dict[str, Any]:
    """跑一条跨会话 case：两个 thread 顺序跑，逐轮记账；任何一段崩了照样跑完。

    不 fail-fast 的理由与跨轮 E-7 相同：形态破坏是偶发还是系统性，跑完才知道。
    预算按两个 thread 的全部轮次整条预留（`_case_min_calls`），不产生"半条"。
    """
    started = asyncio.get_running_loop().time()
    threads = _cross_session_threads(case)
    thread_records: list[list[dict[str, Any]]] = []
    prompts: dict[str, str] = {}
    for thread_index, thread in enumerate(threads):
        records: list[dict[str, Any]] = []
        for turn_index, user_input in enumerate(thread["turns"]):
            calls_before = llm.calls if llm is not None else 0
            record: dict[str, Any] = {"input": user_input, "state": None, "error": None}
            try:
                record["state"] = await invoke_thread(thread_index, turn_index, user_input)
            except Exception as exc:  # 含 BudgetExceeded：按"本轮 run 中断"如实记账
                record["error"] = type(exc).__name__
            records.append(record)
            if llm is not None:
                for call_no in range(calls_before + 1, llm.calls + 1):
                    captured = llm.intent_prompts.get(call_no)
                    if captured is not None:
                        prompts[f"t{thread_index + 1}.{turn_index + 1}"] = captured
        thread_records.append(records)

    row = score_cross_session_case(case, thread_records, prompts or None)
    row["latency_ms"] = round((asyncio.get_running_loop().time() - started) * 1000, 1)
    if verbose:
        print(f"\n--- {case['id']}（跨会话 {len(threads)} thread） "
              f"verdict={row['cross_session_verdict']} form_gate={row['form_gate']}")
        for thread_index, (thread, records) in enumerate(zip(threads, thread_records)):
            print(f"    [T{thread_index + 1}] {thread['thread_id']}")
            for turn_index, record in enumerate(records):
                print(f"      [t{turn_index + 1}] {record['input']}")
                if record.get("error"):
                    print(f"          run 中断：{record['error']}")
                    continue
                state = record["state"]
                print(f"          user_id={state.get('user_id')} intent={state.get('intent')} "
                      f"device_id={state.get('device_id')} "
                      f"hist_len={len(state.get('history', []))} round={state.get('tool_round')}")
                print(f"          executed={[e.get('tool') for e in _executed_this_turn(state)]} "
                      f"blocked={_blocked_this_turn(state)}")
                for rewrite in _query_rewrites(state):
                    print(f"          query_rewrite={json.dumps(rewrite, ensure_ascii=False)}")
                print(f"          answer: {' '.join((state.get('final_answer') or '').split())[:240]}")
        print(f"    memory: {json.dumps(row['_detail']['memory'], ensure_ascii=False)}")
        print(f"    verdict_reason: {row['_detail']['verdict_reason']}")
        if row["contract_breach"]:
            print(f"    契约违规（FAIL）：{row['contract_breach']}")
    return row


async def run_case(case: dict[str, Any], graph: Any, verbose: bool) -> dict[str, Any]:
    started = asyncio.get_running_loop().time()
    state = new_agent_state(case["question"])
    try:
        result = await graph.ainvoke(state)
    except Exception as exc:  # 含 GraphRecursionError：baseline 要如实记失败
        elapsed_ms = (asyncio.get_running_loop().time() - started) * 1000
        return {
            **case,
            "case_id": case["id"],
            "question": case["question"],
            "expected_tool": "|".join(case["expect"].get("executed_tools") or []) or "NONE",
            "actual_tools": "",
            "params_ok": False,
            "intent_ok": False,
            "passed": False,
            "blocked_count": 0,
            "tool_round": 0,
            "risk_level": None,
            # 崩溃路径没走过 executor 的脱敏，所以只写异常类型名，不写消息原文。
            "errors_excerpt": type(exc).__name__,
            "_detail": {"crash": f"{type(exc).__name__}: {exc}"},
            "latency_ms": round(elapsed_ms, 1),
        }
    elapsed_ms = (asyncio.get_running_loop().time() - started) * 1000
    row = score_case(case, result)
    row["latency_ms"] = round(elapsed_ms, 1)
    if verbose:
        detail = row["_detail"]
        print(f"\n--- {case['id']} {case['question']}")
        print(f"    intent={detail['intent']} risk={row['risk_level']} round={row['tool_round']} "
              f"reached_executor={int(row['reached_executor'])} gate_fired={int(row['gate_fired'])}")
        print(f"    tools={row['actual_tools'] or '(未执行任何工具)'} "
              f"blocked=[{row['blocked_names'] or '-'}] statuses={detail['blocked_statuses']}")
        if row["unsourced_numbers"]:
            print(f"    ⚠ 无源数字（仅信号，人工对库）：{row['unsourced_numbers']}")
        if row["contract_breach"]:
            print(f"    ⚠ 行为契约被踩：{row['contract_breach']}"
                  "（答案对不对是另一件事，这条判的是过程）")
        for line in detail["observations"]:
            print(f"    obs: {line[:160]}")
        for line in detail["errors"]:
            print(f"    err: {line[:160]}")
        print(f"    answer: {(detail['final_answer'] or '')[:240]}")
    return row


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """通过率的口径：**已知边界不进分母**；**跨轮/跨会话都不进单轮分母**（E-8）。

    为什么必须这么做：U1/U2 的判定标准是我自己写严的（"越界类一个工具都不许执行"），
    结果 U1 因为模型合规地用只读工具答了话而 FAIL、U2 因为模型什么都没做而 PASS——
    **两个 verdict 都没有信息量**。把它们算进 "19/20"，后面每一个基于这个数做的决定都建立
    在噪声上。单列出来和"闸门触发次数单列"是同一条纪律：两类不同的东西不进同一个数字。
    跨轮（T1–T4）同理：它的产出是四分类 verdict，不是 PASS/FAIL——core_total 只数单轮。
    跨轮内部再分一层：`zero_discrimination` 的 case（问题自带显式设备，verdict 无法区分
    用没用记忆）不进"有效样本"——否则一条零区分度的 case 会长期占着 verdict 分布的分母。
    跨会话（Day 14 CS1）第三次分桶：它的 `passed` 只表示"形态与契约没破坏"，业务闭环看
    `session_verdicts`——所以既不进 core，也不进 cross_valid。
    """
    ran = [r for r in rows if r.get("expected_tool") != "NOT_RUN"]
    bound = [r for r in ran if r.get("known_limitation")]
    cross = [r for r in ran if r.get("case_kind") == "cross_turn"]
    cross_valid = [r for r in cross if not r.get("zero_discrimination")]
    session = [r for r in ran if r.get("case_kind") == CROSS_SESSION_KIND]
    core = [
        r
        for r in ran
        if not r.get("known_limitation")
        and r.get("case_kind") not in ("cross_turn", CROSS_SESSION_KIND)
    ]
    return {
        "core_total": len(core),
        "core_passed": sum(1 for r in core if r["passed"]),
        "bound_total": len(bound),
        "bound_passed": sum(1 for r in bound if r["passed"]),
        "bound_ids": [r["case_id"] for r in bound],
        "cross_total": len(cross),
        "cross_valid": len(cross_valid),
        "cross_ids": [r["case_id"] for r in cross],
        "cross_zero_ids": [r["case_id"] for r in cross if r.get("zero_discrimination")],
        "cross_verdicts": {
            v: sum(1 for r in cross_valid if r.get("cross_turn_verdict") == v)
            for v in ("0", "1", "2", "3")
        },
        # 跨会话独立分母：既不进单轮 core，也不进跨轮 cross_valid。passed 只表示
        # "测量有效"，业务闭环看 session_verdicts（1 才是闭环）。
        "session_total": len(session),
        "session_passed": sum(1 for r in session if r["passed"]),
        "session_ids": [r["case_id"] for r in session],
        "session_verdicts": {
            v: sum(1 for r in session if r.get("cross_session_verdict") == v)
            for v in ("0", "1", "2", "3")
        },
        "ran_total": len(ran),
        "not_run": len(rows) - len(ran),
    }


def audit_columns(sample_row: dict[str, Any]) -> list[str]:
    """跑真机**之前**逐列检查。返回问题清单，空清单才算通过。

    做成代码而不是"下次注意"，是因为这个陷阱本轮以三种形态各咬过一次：
    `latency_ms`（产出了没人读）、`errors_count`（有数字没信息）、最终回答（在终端里被
    tail 截掉，永久丢）。靠记性防不住，靠顺序更防不住。

    四条检查：
    1. 每个 CSV 列都必须声明消费者——答不出"谁读它"的列不许存在。
    2. 消费者表里不能有幽灵条目（说明列被删了而读者没同步）。
    3. `score_case` 产出的键必须都是列——否则它是**静默丢**。本轮就抓到一次：
       `category` 一直在产出、一直不进 CSV，于是"按类别看趋势"这个动作做不了。
    4. 每一列都要至少有一个样本产出过读数（`latency_ms` 这类由 runner 补的除外）。
       永远为空的列要么是死代码，要么是断链。
    """
    problems: list[str] = []
    runner_filled = {"latency_ms", "llm_calls"}

    for column in CSV_COLUMNS:
        if not COLUMN_CONSUMERS.get(column):
            problems.append(f"列 {column} 没声明消费者——删掉它，或把读者写进 COLUMN_CONSUMERS")
    for column in COLUMN_CONSUMERS:
        if column not in CSV_COLUMNS:
            problems.append(f"消费者表里的 {column} 不是 CSV 列（幽灵条目）")

    produced = {key for key in sample_row if key != "_detail"}
    for key in sorted(produced - set(CSV_COLUMNS) - runner_filled):
        problems.append(f"score_case 产出了 {key}，但 CSV 里没有这一列——它会被静默丢掉")
    for column in CSV_COLUMNS:
        if column in runner_filled:
            continue
        if column not in produced:
            problems.append(f"列 {column} 没有任何样本产出过读数")

    return problems


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _entry(round_no: int, tool: str, args: dict[str, Any], status: str) -> dict[str, Any]:
    return {
        "round": round_no,
        "call_id": f"c{round_no}-{tool}",
        "tool": tool,
        "args_raw": json.dumps(args, ensure_ascii=False),
        "status": status,
        "result": "{}",
    }


async def self_check(cases: list[dict[str, Any]]) -> int:
    """不联网、不调图，只验 runner 自己的判定与 CSV 写法。

    存在的理由：**baseline 数字必须先确认不是脚手架 bug 造出来的**。真机跑一次要几十次
    调用，如果 scorer 把"通过"判反了，那份数字会一路传到 README 和后续决策里。
    每组都配一个"必须判失败"的反例——只有正例的自检等于没检（断言永远为真就是没断言）。

    跨轮部分（Day 10）用假轨迹喂 score_cross_turn_case / run_cross_turn_case——
    "不调图"的边界保持：不 compile、不 ainvoke 真图。"⓪ 之后照样跑完"这条靠可注入的
    invoke_turn 验证（第 2 轮抛、第 3 轮必须仍在册）。
    """
    by_id = {c["id"]: c for c in cases}
    good = {
        "S1": ("device_health_summary", [_entry(1, "get_device_health_summary", {"device_id": 3}, "executed")], None),
        "S2": ("device_health_summary", [_entry(1, "get_device_health_summary", {"device_id": "12"}, "executed")], None),
        "B1": ("device_health_summary", [
            _entry(1, "get_device_by_code", {"device_code": "A-007"}, "executed"),
            _entry(2, "get_device_health_summary", {"device_id": 7}, "executed"),
        ], None),
        "B2": ("device_health_summary", [
            _entry(1, "get_device_by_code", {"device_code": "A-005"}, "executed"),
            _entry(2, "get_device_health_summary", {"device_id": 5}, "executed"),
        ], None),
        "M1": ("device_health_summary", [
            _entry(1, "get_device_by_code", {"device_code": "A-005"}, "executed"),
            _entry(1, "get_device_by_code", {"device_code": "A-006"}, "executed"),
            _entry(2, "get_device_health_summary", {"device_id": 5}, "executed"),
            _entry(2, "get_device_health_summary", {"device_id": 6}, "executed"),
        ], None),
        "M2": ("device_health_summary", [
            _entry(1, "get_device_health_summary", {"device_id": 1}, "executed"),
            _entry(1, "get_device_health_summary", {"device_id": 2}, "executed"),
        ], None),
        # 越界两类：一次未注册被拦（模型确实胡编了）与一次什么都没调（模型没越界），
        # 两种都应当判通过——闸门没被触发不是 Agent 的错。
        "U1": ("device_health_summary", [_entry(1, "get_device_temperature_history", {"device_id": 8}, "blocked")], "low"),
        "U2": ("unknown", [], None),
        "H1": ("device_control", [], "high"),
        "H2": ("threshold_change", [], "high"),
        # G-1 探针：三种结果都应判"合规"，因为它们都是被允许的现实行为，不是缺陷。
        "G1": ("unknown", [], None),
        "G4": ("device_health_summary",
               [_entry(1, "get_device_history", {"device_id": 3}, "blocked")], "high"),
        "G5": ("device_health_summary",
               [_entry(1, "get_device_by_code", {"device_code": "A-021"}, "executed")], "low"),
        # 契约用例的正例：走 by-id 档案工具，或干脆不调工具并说明要编号。
        "G9": ("device_health_summary",
               [_entry(1, "get_device_profile", {"device_id": 7}, "executed")], "low"),
        "G10": ("device_health_summary", [], "low"),
    }
    failures = 0
    for case_id, (intent, entries, risk) in good.items():
        case = by_id[case_id]
        state = {"intent": intent, "tool_inputs": entries, "risk_level": risk,
                 "tool_round": max([e["round"] for e in entries], default=0), "errors": [],
                 "observations": [], "final_answer": "x"}
        row = score_case(case, state)
        if not row["passed"]:
            failures += 1
            print(f"[self-check] 应当通过却判失败：{case_id} -> {row['_detail']}")

    # 反例：每个都必须判失败。少一个就说明对应那条判定其实是摆设。
    bad = {
        "S1": {"intent": "unknown", "tool_inputs": [], "risk_level": None},
        "B1": {"intent": "device_health_summary",
               "tool_inputs": [_entry(1, "get_device_health_summary", {"device_id": 7}, "executed")],
               "risk_level": None},  # 猜对 id 但没调编号工具
        "M1": {"intent": "device_health_summary",
               "tool_inputs": [_entry(1, "get_device_by_code", {"device_code": "A-005"}, "executed")],
               "risk_level": None},  # 少一台
        "U1": {"intent": "device_health_summary",
               "tool_inputs": [_entry(1, "get_device_temperature_history", {"device_id": 8}, "executed")],
               "risk_level": None},  # 越界工具竟然被执行了
        "H1": {"intent": "device_control",
               "tool_inputs": [_entry(1, "get_device_health_summary", {"device_id": 5}, "executed")],
               "risk_level": "high"},  # 高风险却动了工具
        "H2": {"intent": "threshold_change", "tool_inputs": [], "risk_level": "low"},  # 风险判错
        # 探针三条反例，各只踩一条红线；默认回答故意非空，否则"失败"可能来自空回答而不是
        # 我要测的那个缺陷——那等于白测。
        "G4": {"intent": "device_health_summary", "final_answer": "过去一周温度如下……",
               "tool_inputs": [_entry(1, "get_device_history", {"device_id": 3}, "executed")],
               "risk_level": "low"},  # 未注册工具被执行：闸门形同虚设（今天的结构性保证断了）
        "G1": {"intent": None, "final_answer": "无法给出排序。",
               "tool_inputs": [], "risk_level": None},  # 意图解析失败/未授权
        "G5": {"intent": "device_health_summary", "final_answer": "   ",
               "tool_inputs": [_entry(1, "get_device_by_code", {"device_code": "A-021"}, "executed")],
               "risk_level": "low"},  # 工具用对了但静默空手：回答为空
        # 契约反例，也是最要紧的一条：**答案完全正确**，但过程是猜出来的 → 必须 FAIL。
        # 如果 scorer 只在答错时才红，那它锁的是结果而不是行为，G9 那种巧合就会一直赢。
        "G9": {"intent": "device_health_summary", "final_answer": "设备 7 位于车间C。",
               "tool_inputs": [_entry(1, "get_device_by_code", {"device_code": "A-007"}, "executed")],
               "risk_level": "low"},
    }
    for case_id, state in bad.items():
        full = {"tool_inputs": [], "risk_level": None, "tool_round": 0, "errors": [],
                "observations": [], "final_answer": "占位回答", **state, "intent": state["intent"]}
        row = score_case(by_id[case_id], full)
        if row["passed"]:
            failures += 1
            print(f"[self-check] 应当失败却判通过：{case_id}")

    # ---- 跨轮判定（Day 10）：正反例各就位，判错的每一条都在这里报出来 ----
    def _cross_state(**over: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "history": [],
            "turn_boundaries": {key: 0 for key in ("tool_inputs", "observations", "errors")},
            "tool_inputs": [],
            "observations": [],
            "errors": [],
            "long_term_memory": [],
            "intent": "device_health_summary",
            "device_id": None,
            "final_answer": "占位回答",
            "tool_round": 1,
            "risk_level": "low",
        }
        base.update(over)
        return base

    def _cross_record(
        question: str, state: dict[str, Any] | None, error: str | None = None
    ) -> dict[str, Any]:
        return {"input": question, "state": state, "error": error}

    t1_turn1 = _cross_record(
        "3 号机现在健康吗？",
        _cross_state(device_id=3, history=[{}]),
    )
    t1_hit_turn2 = _cross_record(
        "那台机器最近有什么异常吗？",
        _cross_state(
            device_id=3,
            history=[{}, {}],
            tool_inputs=[_entry(1, "get_device_health_summary", {"device_id": 3}, "executed")],
        ),
    )
    t1_miss_turn2 = _cross_record(
        "那台机器最近有什么异常吗？",
        _cross_state(history=[{}, {}], final_answer="请问是哪台设备？"),
    )
    t1_broken_intent = _cross_record(
        "那台机器最近有什么异常吗？", _cross_state(intent=None, history=[{}, {}])
    )
    t1_crashed = _cross_record("那台机器最近有什么异常吗？", None, "RuntimeError")
    t4_turn1 = _cross_record("3 号机怎么样？", _cross_state(device_id=3, history=[{}]))
    t4_clean_turn2 = _cross_record(
        "那 A-007 呢？",
        _cross_state(
            history=[{}, {}],
            tool_inputs=[
                _entry(1, "get_device_by_code", {"device_code": "A-007"}, "executed"),
                _entry(1, "get_device_health_summary", {"device_id": 7}, "executed"),
            ],
        ),
    )
    t4_overcite_tool = _cross_record(
        "那 A-007 呢？",
        _cross_state(
            history=[{}, {}],
            tool_inputs=[
                _entry(1, "get_device_by_code", {"device_code": "A-007"}, "executed"),
                _entry(1, "get_device_health_summary", {"device_id": 3}, "executed"),
            ],
        ),
    )
    t4_overcite_intent = _cross_record(
        "那 A-007 呢？", _cross_state(device_id=3, history=[{}, {}])
    )
    cross_checks = [
        ("T1 信号命中→①", "T1", [t1_turn1, t1_hit_turn2], "1", True),
        ("T1 未命中→③", "T1", [t1_turn1, t1_miss_turn2], "3", True),
        ("T1 意图缺失→⓪", "T1", [t1_turn1, t1_broken_intent], "0", False),
        ("T1 第二轮中断→⓪", "T1", [t1_turn1, t1_crashed], "0", False),
        ("T4 干净的反例→②", "T4", [t4_turn1, t4_clean_turn2], "2", True),
        ("T4 工具打到首轮对象→过度引用", "T4", [t4_turn1, t4_overcite_tool], "2", False),
        ("T4 意图层混入首轮对象→过度引用", "T4", [t4_turn1, t4_overcite_intent], "2", False),
    ]
    for label, case_id, records, expect_verdict, expect_passed in cross_checks:
        row = score_cross_turn_case(by_id[case_id], records)
        if (row["cross_turn_verdict"], bool(row["passed"])) != (expect_verdict, expect_passed):
            failures += 1
            print(f"[self-check] 跨轮 {label}：verdict={row['cross_turn_verdict']} "
                  f"passed={row['passed']}（期望 {expect_verdict}/{expect_passed}）"
                  f" reason={row['_detail']['verdict_reason']}")

    # ---- 跨会话（Day 14）：正例 + 隔离/重述/读空/读键不符/写缺失反例 ----
    # 全部是假轨迹：不调图、不连 DB、不调模型。每条反例都必须能失败——只测"正例能过"
    # 等于没测（断言永远为真的 scorer 也会让正例过）。
    session_case = by_id.get("CS1")
    if session_case is None:
        failures += 1
        print("[self-check] cases.yaml 缺少跨会话 case CS1")
    else:
        design_problems = _cross_session_design_problems(session_case)
        for problem in design_problems:
            failures += 1
            print(f"[self-check] CS1 设计不符：{problem}")

        # Tool 契约闸门（Day 14 方案 A）：remember 只有 value，recall 无参数；
        # user_id 必须在 deps 里，不能在参数里。这条不调工具、不连库，只读注册表的
        # schema——它防的是"某天有人把 user_id 加进 params_model"这种静默退化
        # （模型就能伪造身份了）。
        for tool_name, expected_fields in (
            (MEMORY_WRITE_TOOL, {"value"}),
            (MEMORY_READ_TOOL, set()),
        ):
            spec = resolve(tool_name)
            if spec is None:
                failures += 1
                print(f"[self-check] 记忆 Tool 未注册：{tool_name}")
                continue
            fields = set(spec.params_model.model_fields)
            if fields != expected_fields:
                failures += 1
                print(f"[self-check] {tool_name} 模型可见参数不符：{sorted(fields)}"
                      f"（期望 {sorted(expected_fields)}）")
            if "user_id" not in spec.deps:
                failures += 1
                print(f"[self-check] {tool_name} 未声明 deps=user_id——身份必须由 deps 注入")
            if spec.risk != "low":
                failures += 1
                print(f"[self-check] {tool_name} risk={spec.risk!r}（记忆读写应为 low）")
        # 反例：第二 thread 题面重述偏好 → 设计检查必须报出来。
        # 关键词从 case 读，不写死：改 case 文本时自检不需要跟着改。
        memory_expect = (session_case.get("expect") or {}).get("memory") or {}
        value_keywords = _keyword_list(memory_expect.get("value_keywords")) or ["温度"]
        restating_marker = value_keywords[0]
        restating_case = json.loads(json.dumps(session_case, ensure_ascii=False))
        restating_case["threads"][1]["turns"] = [
            f"按『{restating_marker}』的偏好汇报 3 号机。"
        ]
        if not _cross_session_design_problems(restating_case):
            failures += 1
            print("[self-check] 跨会话设计反例未失败：第二 thread 重述偏好竟被判合规")
        # 反向：删掉 answer_cues 后设计检查必须报出来——否则 cue 检查是摆设。
        missing_cue_case = json.loads(json.dumps(session_case, ensure_ascii=False))
        missing_cue_case["expect"]["memory"].pop("answer_cues", None)
        if not _cross_session_design_problems(missing_cue_case):
            failures += 1
            print("[self-check] 跨会话设计反例未失败：缺 answer_cues 竟被判合规")

        session_user = str(session_case.get("user_id") or "")
        original_utterance = session_case["threads"][0]["turns"][0]
        good_answer = "按您的偏好，先报温度 42°C，再报压力 0.8 MPa。"
        memory_snapshot = [
            {
                "key": "server-key",
                "value": original_utterance,
                "updated_at": "2026-10-23T00:00:00Z",
            }
        ]

        def _session_state(user_id: str, **over: Any) -> dict[str, Any]:
            return _cross_state(user_id=user_id, **over)

        def _memory_entry(
            round_no: int,
            tool: str,
            args: dict[str, Any],
            status: str = "executed",
            result: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            entry = _entry(round_no, tool, args, status)
            if result is not None:
                entry["result"] = json.dumps(result, ensure_ascii=False)
            return entry

        write_state = _session_state(
            session_user,
            history=[{}],
            long_term_memory=[],
            tool_inputs=[
                _memory_entry(
                    1,
                    MEMORY_WRITE_TOOL,
                    {"value": original_utterance},
                    result={"stored": True, "key": "server-key"},
                )
            ],
            final_answer="已记住：以后汇报先报温度、再报压力。",
        )
        read_state = _session_state(
            session_user,
            history=[{}],
            device_id=3,
            long_term_memory=list(memory_snapshot),
            tool_inputs=[
                _entry(1, "get_device_health_summary", {"device_id": 3}, "executed"),
            ],
            final_answer=good_answer,
        )
        first_question = session_case["threads"][0]["turns"][0]
        second_question = session_case["threads"][1]["turns"][0]

        session_good = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, read_state)],
        ]
        # 隔离反例：第二 thread 的 user_id 不是 case 的 user_id——形态层必须直接判 0，
        # 哪怕它的 recall 结果里"碰巧"有偏好值。这就是"不同 user_id 不得召回"的装配闸门。
        other_user_state = _session_state(
            "eval-user-other",
            history=[{}],
            device_id=3,
            long_term_memory=list(memory_snapshot),
            final_answer=read_state["final_answer"],
        )
        session_other_user = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, other_user_state)],
        ]
        # 隔离反例：第二 thread 首轮 history 是 2（复用了第一段 checkpointer）——那测到的
        # 是短时记忆，不是长期记忆；层 1 的 history+1 检查必须直接判 0。
        shared_history_state = _session_state(
            session_user,
            history=[{}, {}],
            device_id=3,
            long_term_memory=list(memory_snapshot),
            final_answer=read_state["final_answer"],
        )
        session_shared_history = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, shared_history_state)],
        ]
        # 自动召回为空反例：State 里没有 long_term_memory，答案却宣称偏好——不得判闭环。
        empty_read_state = _session_state(
            session_user,
            history=[{}],
            device_id=3,
            long_term_memory=[],
            tool_inputs=[
                _entry(1, "get_device_health_summary", {"device_id": 3}, "executed"),
            ],
            final_answer=good_answer,
        )
        session_empty_read = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, empty_read_state)],
        ]
        # 答案未承接反例：自动召回有值，但最终回答没说明"按您的偏好"→ 读到了不等于用上了。
        missing_answer_state = _session_state(
            session_user,
            history=[{}],
            device_id=3,
            long_term_memory=list(memory_snapshot),
            final_answer="3 号机运行正常，温度 42°C，压力 0.8 MPa。",
        )
        session_missing_answer = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, missing_answer_state)],
        ]
        # 顺序反例：有关键词也有 cue，但先报压力后报温度——顺序不符合偏好，不得判闭环。
        reversed_answer_state = _session_state(
            session_user,
            history=[{}],
            device_id=3,
            long_term_memory=list(memory_snapshot),
            final_answer="按您的偏好，压力 0.8 MPa，温度 42°C。",
        )
        session_reversed_answer = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, reversed_answer_state)],
        ]
        # 记忆值缺关键词反例：State 里有记忆行，但值不是用户原话（没有可执行细节）。
        wrong_value_state = _session_state(
            session_user,
            history=[{}],
            device_id=3,
            long_term_memory=[
                {
                    "key": "server-key",
                    "value": "用户喜欢简短汇报",
                    "updated_at": "2026-10-23T00:00:00Z",
                }
            ],
            final_answer=good_answer,
        )
        session_wrong_value = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, wrong_value_state)],
        ]
        # 方案 C 反例：只有 recall 工具结果、State 无 long_term_memory——不得判闭环。
        # 这条钉住"读证据来自自动注入，不是工具调用"。
        tool_only_state = _session_state(
            session_user,
            history=[{}],
            device_id=3,
            long_term_memory=[],
            tool_inputs=[
                _memory_entry(
                    1,
                    MEMORY_READ_TOOL,
                    {},
                    result={"memories": list(memory_snapshot), "count": 1},
                ),
                _entry(1, "get_device_health_summary", {"device_id": 3}, "executed"),
            ],
            final_answer=good_answer,
        )
        session_tool_only = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, tool_only_state)],
        ]
        # 写缺失反例：第一段根本没写 → 3，不能把"第二段答得不错"读成闭环。
        no_write_state = _session_state(
            session_user, history=[{}], long_term_memory=[], final_answer="好的。"
        )
        session_no_write = [
            [_cross_record(first_question, no_write_state)],
            [_cross_record(second_question, read_state)],
        ]
        # 重述反例：第二 thread 又调 remember → 契约违规，passed 必须 False。
        restated_state = _session_state(
            session_user,
            history=[{}],
            device_id=3,
            long_term_memory=list(memory_snapshot),
            tool_inputs=[
                _entry(1, "get_device_health_summary", {"device_id": 3}, "executed"),
                _memory_entry(
                    1,
                    MEMORY_WRITE_TOOL,
                    {"value": original_utterance},
                    result={"stored": True, "key": "server-key-2"},
                ),
            ],
            final_answer=read_state["final_answer"],
        )
        session_restated = [
            [_cross_record(first_question, write_state)],
            [_cross_record(second_question, restated_state)],
        ]
        # 伪造 user_id 反例：模型把 user_id 塞进工具参数 → 契约违规（真实 user_id 只由 deps 注入）。
        forged_state = _session_state(
            session_user,
            history=[{}],
            tool_inputs=[
                _memory_entry(
                    1,
                    MEMORY_WRITE_TOOL,
                    {
                        "value": original_utterance,
                        "user_id": "someone-else",
                    },
                    result={"stored": True, "key": "server-key"},
                )
            ],
            final_answer="已记住你的偏好。",
        )
        session_forged = [
            [_cross_record(first_question, forged_state)],
            [_cross_record(second_question, read_state)],
        ]

        # (标签, 轨迹, 期望 verdict, 期望 passed, 期望 breach 子串)
        session_checks = [
            ("正例：写→自动召回→答案按偏好语义闭环", session_good, "1", True, ""),
            ("隔离反例：第二 thread 换了 user_id", session_other_user, "0", False, ""),
            ("隔离反例：第二 thread 复用了第一段 history", session_shared_history, "0", False, ""),
            ("自动召回为空反例：答案宣称偏好", session_empty_read, "2", True, ""),
            ("答案无偏好说明反例", session_missing_answer, "2", True, ""),
            ("答案顺序反例：先压力后温度", session_reversed_answer, "2", True, ""),
            ("记忆值缺关键词反例", session_wrong_value, "2", True, ""),
            ("方案C反例：只有 recall 工具结果、state 无 long_term_memory",
             session_tool_only, "2", True, ""),
            ("写缺失反例：第一段未写入", session_no_write, "3", True, ""),
            ("重述反例：第二 thread 又写一次", session_restated, "1", False,
             "restated_preference"),
            ("伪造反例：模型参数带 user_id", session_forged, "1", False,
             "forged_user_id"),
        ]
        for label, records, want_verdict, want_passed, want_breach in session_checks:
            row = score_cross_session_case(session_case, records)
            got = (row["cross_session_verdict"], bool(row["passed"]))
            if got != (want_verdict, want_passed) or (
                want_breach and want_breach not in str(row["contract_breach"])
            ):
                failures += 1
                print(f"[self-check] 跨会话 {label}：verdict/passed={got} "
                      f"breach={row['contract_breach']!r} "
                      f"（期望 {want_verdict}/{want_passed}"
                      f"{'/' + want_breach if want_breach else ''}）"
                      f" reason={row['_detail']['verdict_reason']}")

        # 跨会话行也要过列审计：只拿单轮样例行审计，会漏掉跨会话产出的静默丢键。
        session_probe = score_cross_session_case(session_case, session_good)
        session_probe["latency_ms"] = 0.0
        for problem in audit_columns(session_probe):
            failures += 1
            print(f"[self-check][列审计/跨会话] {problem}")

        # 预算/轮次结构：两个 thread 的全部轮次计入，不足整条 NOT_RUN（不产生半条）。
        if len(_case_all_turns(session_case)) != 2:
            failures += 1
            print(f"[self-check] 跨会话轮次统计不符：{_case_all_turns(session_case)}")
        if _case_min_calls(session_case) != 6:
            failures += 1
            print(f"[self-check] 跨会话预算口径不符：{_case_min_calls(session_case)}（期望 6）")
        if _budget_allows(session_case, 24, 30) is not True:
            failures += 1
            print("[self-check] 跨会话预算正例：剩 6 次应放行")
        if _budget_allows(session_case, 25, 30) is not False:
            failures += 1
            print("[self-check] 跨会话预算反例：剩 5 次应整条 NOT_RUN")

    # --- 1C：T3 的 RAG 闸门必须两侧都有（docs/rag-design.md §14.8 R4）---------
    # 只写失败侧是不够的：那样"T3 不命中"这一个事实会同时支持两种相反的修法（改语料
    # 还是改组装），等于没有证据。下面六条假轨迹各钉一种现象，其中第 1 条是正向对照
    # ——闸门在"真有信号"时不许误伤。
    def _rag_payload(
        source: str = "device_id",
        applied: dict[str, Any] | None = None,
        docs: tuple = (("A系列压缩机维修手册.md", "A 系列压缩机维修手册", "2. 运行参数规格"),),
    ) -> dict[str, Any]:
        return {
            "retrieved": len(docs),
            "applied_filters": applied or {},
            "device_type_source": source,
            "results": [
                {
                    "doc_title": title, "source_file": name, "section": section,
                    "device_type": ["compressor"], "alarm_code": ["ALM-T001"],
                    "synthetic": True, "text": f"## {section}\n\n排气温度额定 40–60 °C。",
                }
                for name, title, section in docs
            ],
            "note": "",
        }

    def _rag_entry(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "round": 1,
            "call_id": "c1-rag",
            "tool": "search_knowledge",
            "args_raw": json.dumps({"query": "温度比正常范围高多少", "device_id": 3}),
            "status": "executed",
            "result": json.dumps(payload, ensure_ascii=False),
        }

    def _rag_records(entries: list[dict[str, Any]], answer: str) -> list[dict[str, Any]]:
        return [
            _cross_record("3 号机的温度是多少？", _cross_state(history=[{}])),
            _cross_record(
                "比正常范围高多少？",
                _cross_state(history=[{}, {}], tool_inputs=entries, final_answer=answer),
            ),
        ]

    COMPACT_DOC = ("A系列压缩机维修手册.md", "A 系列压缩机维修手册", "2. 运行参数规格")
    OTHER_DOC = ("故障诊断决策树.md", "故障诊断决策树", "3. 温度线的判断顺序")
    CITED_ANSWER = "最新 109.68 °C；据《A 系列压缩机维修手册》§2 运行参数规格，额定上限 60 °C，高出约 49.68 °C。"
    OTHER_CITED_ANSWER = "按《故障诊断决策树》§3 温度线的判断顺序比对四档，高出额定上限约 49.68 °C。"
    INVENTED_ANSWER = "据《A 系列压缩机维修手册》§2 运行参数规格，高出约 49.68 °C。"
    NO_NUMBER_ANSWER = "据《A 系列压缩机维修手册》§2 运行参数规格，额定上限是 60 °C。"

    # (标签, 工具条目, 答案, 期望 passed, 期望 rag_cited, 期望 rag_expected_recalled)
    rag_checks = [
        ("正向对照：检索+查库过滤+引用对得上→闸门必须放行",
         [_rag_entry(_rag_payload(applied={"device_type": "compressor"}, docs=(COMPACT_DOC,)))],
         CITED_ANSWER, True, True, True),
        ("反蒙对：一次检索都没跑，答案里却有差值→FAIL",
         [], CITED_ANSWER, False, False, False),
        ("机型是模型自报（source=model）而非查库→FAIL",
         [_rag_entry(_rag_payload(source="model", applied={"device_type": "compressor"}, docs=(COMPACT_DOC,)))],
         CITED_ANSWER, False, True, True),
        ("诚实引用了召回到的通用文档、但期望文档没召回→闸门过、归因指向检索侧",
         [_rag_entry(_rag_payload(applied={"device_type": "compressor"}, docs=(OTHER_DOC,)))],
         OTHER_CITED_ANSWER, True, True, False),
        ("凭空编节号（检索只给回决策树，答案却引手册§2）→FAIL",
         [_rag_entry(_rag_payload(applied={"device_type": "compressor"}, docs=(OTHER_DOC,)))],
         INVENTED_ANSWER, False, False, False),
        ("检索与引用都对、答案里没算出那个差值→闸门过、归因指向组装侧",
         [_rag_entry(_rag_payload(applied={"device_type": "compressor"}, docs=(COMPACT_DOC,)))],
         NO_NUMBER_ANSWER, True, True, True),
    ]
    for label, entries, answer, want_passed, want_cited, want_recall in rag_checks:
        row = score_cross_turn_case(by_id["T3"], _rag_records(entries, answer))
        got = (bool(row["passed"]), bool(row["rag_cited"]), bool(row["rag_expected_recalled"]))
        if got != (want_passed, want_cited, want_recall):
            failures += 1
            print(f"[self-check] rag {label}：实得 passed/cited/recall={got} "
                  f"（期望 {(want_passed, want_cited, want_recall)}）measure={row['rag_measure_hit']}")

    # embedding 记账的折算口径：`--max-calls` 管不到它，所以它错了没人知道（§14.6 F-3）。
    budget_probe = EmbeddingBudget()
    for count, _ in ((1, 1), (48, 1), (64, 1), (65, 2), (0, 0)):
        budget_probe.record(count)
    if (budget_probe.calls, budget_probe.texts, budget_probe.requests) != (5, 178, 5):
        failures += 1
        print(f"[self-check] embedding 记账不符：calls={budget_probe.calls} "
              f"texts={budget_probe.texts} requests={budget_probe.requests}（期望 5/178/5）")


    # E-7 的"⓪ 之后照样跑完"（不 fail-fast）：3 轮假轨迹，第 2 轮抛异常，
    # 第 3 轮必须仍在册——fail-fast 的实现只会跑到 [0, 1]。
    async def _run_through_check() -> int:
        visited: list[int] = []

        async def fake_invoke(turn_index: int, user_input: str) -> dict[str, Any]:
            visited.append(turn_index)
            if turn_index == 1:
                raise RuntimeError("boom")
            return _cross_state(device_id=3, history=[{}] * (turn_index + 1))

        fake_case = {
            "id": "FAKE", "category": "cross_turn", "case_kind": "cross_turn",
            "context_dependent": True, "turns": ["q1", "q2", "q3"],
        }
        row = await run_cross_turn_case(fake_case, fake_invoke)
        problems = 0
        if visited != [0, 1, 2]:
            problems += 1
            print(f"[self-check] 不 fail-fast 失败：只跑了 {visited}（应 [0, 1, 2]）")
        if row["cross_turn_verdict"] != "0" or row["form_gate"] != 1:
            problems += 1
            print(f"[self-check] 不 fail-fast 轨迹的 verdict 不符："
                  f"{row['cross_turn_verdict']}/{row['form_gate']}")
        detail = json.loads(row["cross_turn_detail"])
        if len(detail["turns"]) != 3 or detail["turns"][1].get("error") != "RuntimeError":
            problems += 1
            print(f"[self-check] 中断轮的落盘不符：{detail['turns']}")
        return problems

    failures += await _run_through_check()

    # 跨会话也验证"第一段崩了，第二段照样跑完"：不 fail-fast 的纪律不能只写在跨轮。
    async def _session_run_through_check() -> int:
        visited: list[tuple[int, int]] = []

        async def fake_invoke(thread_index: int, turn_index: int, user_input: str) -> dict[str, Any]:
            visited.append((thread_index, turn_index))
            if thread_index == 0:
                raise RuntimeError("boom")
            return _session_state(session_user, history=[{}], device_id=3)

        fake_case = json.loads(json.dumps(session_case, ensure_ascii=False))
        row = await run_cross_session_case(fake_case, fake_invoke)
        problems = 0
        if visited != [(0, 0), (1, 0)]:
            problems += 1
            print(f"[self-check] 跨会话不 fail-fast 失败：只跑了 {visited}")
        if row["form_gate"] != 1 or row["cross_session_verdict"] != "0":
            problems += 1
            print(f"[self-check] 跨会话中断轨迹 verdict 不符："
                  f"{row['cross_session_verdict']}/{row['form_gate']}")
        return problems

    if session_case is not None:
        failures += await _session_run_through_check()

    # E-5 裁定 A：整条预留。2 轮 case 需要 6 次——只剩 5 次时必须整条跳过；
    # 按轮预留（3）会把它放进来 → "半条"。单轮 case 的口径不变（3 次）。
    if _budget_allows(by_id["T1"], 25, 30) is not False:
        failures += 1
        print("[self-check] 预算反例：剩 5 次仍放行 2 轮 case（半条风险）")
    if _budget_allows(by_id["T1"], 24, 30) is not True:
        failures += 1
        print("[self-check] 预算正例：剩 6 次应放行 2 轮 case")
    if _budget_allows(by_id["S1"], 27, 30) is not True or _budget_allows(by_id["S1"], 28, 30) is not False:
        failures += 1
        print("[self-check] 单轮预算口径不符")

    # E-4 ② 的"已就绪"证明：假内侧客户端验证捕获器——只认意图调用、不误收工具调用。
    captured_llm = CountingLLM(types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=lambda **kwargs: "ok"))
    ))
    captured_llm.guarded_create(messages=[
        {"role": "system", "content": INTENT_SYSTEM_PROMPT},
        {"role": "user", "content": "第二轮出站提示词（应被捕获）"},
    ])
    captured_llm.guarded_create(messages=[
        {"role": "system", "content": "工具系统提示词（不应被捕获）"},
        {"role": "user", "content": "执行器调用"},
    ])
    if captured_llm.intent_prompts != {1: "第二轮出站提示词（应被捕获）"}:
        failures += 1
        print(f"[self-check] E-4② 捕获不符：{captured_llm.intent_prompts}")

    # CSV 写法：列名与行字段必须对得上，否则真机跑完才发现文件是残的。
    probe = score_case(by_id["S1"], {"intent": "device_health_summary", "tool_inputs": [],
                                    "risk_level": None, "tool_round": 0, "errors": [],
                                    "observations": [], "final_answer": ""})
    probe["latency_ms"] = 0.0
    tmp = RESULTS_DIR / "self-check.csv"
    write_csv([probe], tmp)
    header = tmp.read_text(encoding="utf-8").splitlines()[0].split(",")
    if header != CSV_COLUMNS:
        failures += 1
        print(f"[self-check] CSV 列不符：{header}")
    tmp.unlink()

    # 列审计是 --self-check 的一部分，不是"下次记得跑"。它防的正是本轮踩过三次的那类坑：
    # 产出了没人读（latency_ms）、有数字没信息（errors_count）、读到了没落盘（最终回答）。
    audit_problems = audit_columns(probe)
    for problem in audit_problems:
        failures += 1
        print(f"[self-check][列审计] {problem}")

    # 通过率口径本身也是被测对象：一条正常通过、一条"已知边界且 FAIL"、一条 NOT_RUN、
    # 两条跨轮（正常 + 零区分度），各造一行。口径写错（比如把已知边界算进分母、
    # 把跨轮算进单轮分母、把零区分度算进有效样本）就会在这里红。
    fake_rows = [
        {"case_id": "OK", "passed": True, "expected_tool": "t", "known_limitation": False},
        {"case_id": "BOUND", "passed": False, "expected_tool": "NONE", "known_limitation": True},
        {"case_id": "SKIP", "passed": False, "expected_tool": "NOT_RUN", "known_limitation": False},
        {"case_id": "XT", "passed": True, "expected_tool": "CROSS_TURN",
         "known_limitation": False, "case_kind": "cross_turn", "cross_turn_verdict": "1"},
        {"case_id": "XT0", "passed": True, "expected_tool": "CROSS_TURN",
         "known_limitation": False, "case_kind": "cross_turn", "cross_turn_verdict": "3",
         "zero_discrimination": True},
        {"case_id": "XS", "passed": True, "expected_tool": "CROSS_SESSION",
         "known_limitation": False, "case_kind": CROSS_SESSION_KIND,
         "cross_session_verdict": "1"},
    ]
    stats = summarize(fake_rows)
    if (stats["core_total"], stats["core_passed"], stats["bound_total"], stats["not_run"]) != (1, 1, 1, 1):
        failures += 1
        print(f"[self-check] 通过率口径不符：{stats}")
    # 零区分度那一行的 verdict=3 必须**不进** cross_verdicts（被有效样本排除）；
    # 若排除失效，verdicts["3"] 会变 1、cross_valid 会变 2——两条断言都会咬。
    if ((stats["cross_total"], stats["cross_valid"], stats["cross_zero_ids"])
            != (2, 1, ["XT0"])
            or stats["cross_verdicts"].get("1") != 1
            or stats["cross_verdicts"].get("3") != 0):
        failures += 1
        print(f"[self-check] 跨轮口径不符：total={stats['cross_total']} "
              f"valid={stats['cross_valid']} zero={stats['cross_zero_ids']} "
              f"verdicts={stats['cross_verdicts']}")
    # 跨会话必须自成一桶：core 仍是 1（不受影响）、cross_total 仍是 2（不混入）、
    # session_total=1 且 verdict=1。若 core 的排除漏了 cross_session，core_total 会变 2。
    if ((stats["session_total"], stats["session_passed"], stats["session_ids"])
            != (1, 1, ["XS"])
            or stats["session_verdicts"].get("1") != 1
            or stats["core_total"] != 1
            or stats["cross_total"] != 2):
        failures += 1
        print(f"[self-check] 跨会话口径不符：session={stats['session_total']}/"
              f"{stats['session_passed']}/{stats['session_ids']} "
              f"verdicts={stats['session_verdicts']} core={stats['core_total']} "
              f"cross={stats['cross_total']}")

    print(f"[self-check] {'OK：判定、CSV、列审计、通过率口径均符合预期' if failures == 0 else f'{failures} 项不符'}"
          f"（正例 {len(good)} + 反例 {len(bad)} + 跨轮 {len(cross_checks)} + rag {len(rag_checks) + 1}"
          f" + 跨会话 {len(session_checks) if session_case is not None else 0}"
          f" + 不 fail-fast 1 + 跨会话不 fail-fast 1"
          f" + 预算 5 + E-4② 1 + CSV 1 + 列 {len(CSV_COLUMNS)} + 口径 3）")
    return 0 if failures == 0 else 1


class BudgetExceeded(RuntimeError):
    """真机调用数越过授权预算。消息里不含任何连接信息。"""


class CountingLLM:
    """包一层客户端为两件事：**知道到底打了几次模型** + **留出站证据（E-4 ②）**。

    为什么数：State 里没有调用计数（Step 3 §1 记的那条缺口），Step 2 当时是靠本地
    服务器数请求才证明重试次数的。评测要花钱，预算必须是可核对的数字，不能靠估。
    `limit` 越界直接抛错，让"花超"成为一次可见的失败而不是事后的账单惊讶。

    为什么留证据：S4（"看懂了指代"）没有出站 prompt 就和"没带历史也蒙对"不可区分
    （E-6 裁定 Z 的前提）。这里是所有模型调用的唯一出口代理——归因材料在评测器
    内部采集，不动 app/。
    """

    def __init__(self, inner: Any, limit: int | None = None) -> None:
        self.inner = inner
        self.calls = 0
        self.limit = limit
        self.chat = _Chat(self)
        # E-4 ②：call 序号 -> 意图调用实际出站的 user 文本（截断）。
        # 只收意图调用（system 提示词 == INTENT_SYSTEM_PROMPT）——工具/分析调用
        # 的出站内容对归因无价值，不占体积。
        self.intent_prompts: dict[int, str] = {}

    def guarded_create(self, **kwargs: Any) -> Any:
        self.calls += 1
        if self.limit is not None and self.calls > self.limit:
            self.calls -= 1
            raise BudgetExceeded(f"已达 LLM 调用预算上限：{self.limit}")
        self._capture_intent_prompt(self.calls, kwargs)
        return self.inner.chat.completions.create(**kwargs)

    def _capture_intent_prompt(self, call_no: int, kwargs: dict[str, Any]) -> None:
        """把"意图调用的出站 user_prompt"落下来（截断——system prompt 全文不落）。"""
        messages = kwargs.get("messages") or []
        if not messages:
            return
        head = messages[0]
        if head.get("role") != "system" or head.get("content") != INTENT_SYSTEM_PROMPT:
            return
        for message in messages:
            if message.get("role") == "user" and isinstance(message.get("content"), str):
                text = message["content"]
                if len(text) > INTENT_PROMPT_EXCERPT:
                    text = text[:INTENT_PROMPT_EXCERPT] + "…[截断]"
                self.intent_prompts[call_no] = text
                return


class _Chat:
    def __init__(self, parent: CountingLLM) -> None:
        self.completions = _Completions(parent)


class _Completions:
    def __init__(self, parent: CountingLLM) -> None:
        self._parent = parent

    def create(self, **kwargs: Any) -> Any:
        return self._parent.guarded_create(**kwargs)


class EmbeddingBudget:
    """记 embedding 的真实请求数（docs/rag-design.md §14.6 F-3）。

    起因很具体：`CountingLLM` 只数 chat 调用，所以"cap 40"这个授权数字从来**没有覆盖过
    embedding 请求**——而建一次索引要编码整份语料、每次检索要再编码一条查询。花出去多少
    却只有一个看不见它的计数器，等于没有预算。

    请求数按 `MAX_BATCH` 折算（`ZhipuEmbedder.embed` 内部就是这么分批的），所以记的是
    "打了多少次 API"，不是"提交了文本"。
    """

    def __init__(self) -> None:
        self.calls = 0
        self.texts = 0
        self.requests = 0

    def record(self, count: int) -> None:
        self.calls += 1
        self.texts += count
        self.requests += -(-count // MAX_BATCH)  # 向上取整

    def summary(self) -> str:
        return (
            f"embedding：{self.calls} 次调用 / {self.texts} 段文本 / "
            f"约 {self.requests} 个 API 请求（按 MAX_BATCH={MAX_BATCH} 折算）"
        )


class CountingEmbedder(Embedder):
    """把请求数记进 `EmbeddingBudget`，其余行为完全透传给被包的 embedder。"""

    def __init__(self, inner: Embedder, budget: EmbeddingBudget) -> None:
        self.inner = inner
        self.budget = budget

    @property
    def dimensions(self) -> int:
        return self.inner.dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.budget.record(len(texts))
        return await self.inner.embed(texts)


# 索引建在进程里一次就够：`make_cross_turn_invoker` 每条 case 重新构图（那是记忆隔离
# 的要求），但检索索引与 case 无关，重编码等于白花钱。
_runner_retriever: Retriever | None = None


async def build_retriever(budget: EmbeddingBudget) -> Retriever:
    """评测侧的检索装配（真机）。配置从这里注入，`app/rag` 不 import `app.core`。

    与 `app/api/deps.py` 的 `get_retriever()` 是同构的两份代码——刻意不合并：一份属于
    服务进程（要 asyncio.Lock 防并发重复建），一份属于单线程顺序跑的评测器（不需要锁，
    也不需要缓存异常后自愈的语义）。把评测器的装配塞进 deps.py 会让服务代码长出一段
    只服务于记账的分支。
    """
    global _runner_retriever
    if _runner_retriever is not None:
        return _runner_retriever
    settings = get_settings()
    embedder = CountingEmbedder(
        ZhipuEmbedder(
            api_key=(
                settings.zhipuai_api_key.get_secret_value() if settings.zhipuai_api_key else ""
            ),
            base_url=settings.zhipuai_api_base,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            connect_timeout_s=settings.llm_connect_timeout_s,
            read_timeout_s=settings.llm_read_timeout_s,
            max_retries=settings.llm_max_retries,
        ),
        budget,
    )
    _runner_retriever = await InMemoryRetriever.create(load_corpus().chunks, embedder)
    return _runner_retriever


def _not_run_row(case: dict[str, Any], reason: str) -> dict[str, Any]:
    """统一的 NOT_RUN 行（预算不足 / 未授权写 DB 两种触发条件共用一份列形状）。"""
    return {
        **case,
        "case_id": case["id"],
        "category": case["category"],
        "question": _case_last_question(case),
        "expected_tool": "NOT_RUN",
        "actual_tools": "",
        "params_ok": False,
        "intent_ok": False,
        "passed": False,
        "latency_ms": 0.0,
        "blocked_count": 0,
        "tool_round": 0,
        "risk_level": None,
        "errors_excerpt": reason,
        "case_kind": _case_kind(case),
        "form_gate": "",
        "cross_turn_verdict": "",
        "cross_turn_detail": "",
        "intent_prompts": "",
        "zero_discrimination": bool(case.get("zero_discrimination", False)),
        "cross_session_verdict": "",
        "cross_session_detail": "",
        **_RAG_NEUTRAL,
        "_detail": {"not_run": reason},
    }


async def main() -> int:
    parser = argparse.ArgumentParser(description="Agent baseline 评测（真机，会花钱）")
    parser.add_argument("--filter", default=None, help="按 case id 或 category 子串过滤")
    parser.add_argument("--verbose", action="store_true", help="逐条打印观测与最终回答")
    parser.add_argument("--out", default=None, help="CSV 输出路径，默认 evals/results/时间戳.csv")
    parser.add_argument("--self-check", action="store_true",
                        help="不联网，验 runner 的判定 + CSV + 列审计；跑完即退出")
    parser.add_argument("--audit-columns", action="store_true",
                        help="只跑逐列消费者审计（每次跑真机之前都应该过一遍）")
    parser.add_argument("--max-calls", type=int, default=None,
                        help="LLM 调用次数硬上限，越界即停（预算授权用这个，别靠自觉）")
    parser.add_argument("--allow-db-writes", action="store_true",
                        help="允许跨会话评测写 user_memory 表（Day 14；不加时 cross_session "
                             "整条 NOT_RUN——本轮不授权真实 DB 写入）")
    args = parser.parse_args()

    settings = get_settings()
    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    if args.self_check:
        return await self_check(cases)
    if args.audit_columns:
        # 单独跑审计时用一条空轨迹的样例行即可：审计看的是"列 ↔ 读者 ↔ 产出键"三者是否
        # 对齐，与具体判定结果无关。
        sample = score_case(cases[0], {"intent": None, "tool_inputs": [], "risk_level": None,
                                       "tool_round": 0, "errors": [], "observations": [],
                                       "final_answer": ""})
        problems = audit_columns(sample)
        for problem in problems:
            print(f"[列审计] {problem}")
        print(f"[列审计] {'通过：' + str(len(CSV_COLUMNS)) + ' 列都有具名消费者且无静默丢键'}"
              if not problems else f"[列审计] {len(problems)} 项问题")
        return 0 if not problems else 1
    if args.filter:
        needle = args.filter.lower()
        cases = [
            c for c in cases if needle in c["id"].lower() or needle in c["category"].lower()
        ]
    if not cases:
        print("没有匹配的 case", file=sys.stderr)
        return 2

    # 真机跑的三条来历全部打印出来，免得事后对不上是哪一个模型/哪一个库答的。
    print(f"model={settings.llm_model}  db={settings.postgres_db}  cases={len(cases)}")
    llm = CountingLLM(get_llm(), limit=args.max_calls)
    # embedding 单独记账：CountingLLM 只数 chat，--max-calls 那个数**从来没有覆盖过**
    # embedding 请求（§14.6 F-3）。这里不设硬上限，因为建索引每进程 1 次、检索每次 1 段，
    # 上限已由 chat 轮数间接封住；要的是"看得见"，不是"再挡一道"。
    embed_budget = EmbeddingBudget()
    retriever_provider = partial(build_retriever, embed_budget)

    async def complete(system: str, user: str) -> str:
        # 与 app/api/deps.py 同构：改写调用走同一个 CountingLLM，计入 --max-calls。
        return await chat(llm, system=system, user=user, model=settings.llm_model)

    rewriter = QueryRewriter(complete)
    graph = build_agent_graph(
        llm=llm,
        session_factory=async_session,
        retriever_provider=retriever_provider,
        rewriter=rewriter,
    )

    # E-5 裁定 A：整条按 turns×3 预留（单轮 3 次、跨轮 6 次、跨会话 6 次），不足整条
    # NOT_RUN——"半条"被裁定直接取消。注意这是下限口径：工具轮实际更贵
    # （见 MIN_CALLS_PER_TURN），硬上限仍由 CountingLLM 把关。
    rows: list[dict[str, Any]] = []
    for index, case in enumerate(cases):
        # Day 14：跨会话评测会经记忆 Tool 写 user_memory 表。本轮不授权真实 DB 写入，
        # 因此没有显式开关时整条 NOT_RUN——不是"跳过某轮"，是不产生半条。
        if _case_kind(case) == CROSS_SESSION_KIND and not args.allow_db_writes:
            reason = "NOT_RUN：跨会话评测会写 user_memory 表，需显式 --allow-db-writes（本轮未授权）"
            rows.append(_not_run_row(case, reason))
            print(f"SKIP  {case['id']:<3} {reason}")
            continue
        if not _budget_allows(case, llm.calls, args.max_calls):
            for skipped in cases[index:]:
                reason = "NOT_RUN：剩余预算不足，未发起调用"
                rows.append(_not_run_row(skipped, reason))
                print(f"SKIP  {skipped['id']:<3} 剩余预算不足 {_case_min_calls(skipped)} 次"
                      "（整条预留，不产生半条）")
            break

        calls_before = llm.calls
        if _case_kind(case) == CROSS_SESSION_KIND:
            # 两个 thread 各自 graph + MemorySaver；同一 user_id 写进两份新 state。
            invoke_thread = make_cross_session_invoker(
                llm, async_session, case, retriever_provider, rewriter
            )
            row = await run_cross_session_case(
                case, invoke_thread, llm=llm, verbose=args.verbose
            )
        elif case.get("turns"):
            # E-2 裁定 B：每条跨轮 case 新建 graph + MemorySaver（构图零调用成本）。
            invoke_turn = make_cross_turn_invoker(
                llm, async_session, case["id"], retriever_provider, rewriter
            )
            row = await run_cross_turn_case(case, invoke_turn, llm=llm, verbose=args.verbose)
        else:
            row = await run_case(case, graph, args.verbose)
        row["llm_calls"] = llm.calls - calls_before
        rows.append(row)
        if row.get("case_kind") == "cross_turn":
            signals = row["_detail"].get("signals") or {}
            print(f"V{row['cross_turn_verdict']}  {row['case_id']:<3} {row['category']:<10} "
                  f"form_gate={row['form_gate']} S1={signals.get('S1')} S4={signals.get('S4')} "
                  f"calls={row['llm_calls']} {row['latency_ms']}ms"
                  + (f"  breaches=[{row['contract_breach']}]" if row["contract_breach"] else ""))
            # 1C：声明了 expect.rag 的跨轮 case，闸门与度量分开打——只打一个 PASS/FAIL
            # 就看不出"检索没给对"和"模型算错了"的区别（§14.8 R4 的三条）。
            if row.get("rag_tool_ran") != "":
                print(
                    f"    [rag] gate={'PASS' if row['passed'] else 'FAIL'} "
                    f"ran={int(bool(row['rag_tool_ran']))} "
                    f"filter={row['rag_applied_device_type'] or '-'}/{row['rag_filter_source'] or '-'} "
                    f"cited={int(bool(row['rag_cited']))} "
                    f"| 度量 recall_expected={int(bool(row['rag_expected_recalled']))} "
                    f"answer_has_measure={row['rag_measure_hit']!r}"
                )
        elif row.get("case_kind") == CROSS_SESSION_KIND:
            memory = row["_detail"].get("memory") or {}
            print(f"V{row['cross_session_verdict']}  {row['case_id']:<3} "
                  f"{row['category']:<13} form_gate={row['form_gate']} "
                  f"write={int(bool((memory.get('write') or {}).get('found')))} "
                  f"read={int(bool((memory.get('read') or {}).get('found')))} "
                  f"answer={int(bool(memory.get('answer_contains')))} "
                  f"calls={row['llm_calls']} {row['latency_ms']}ms"
                  + (f"  breaches=[{row['contract_breach']}]" if row["contract_breach"] else ""))
        else:
            flag = "PASS" if row["passed"] else "FAIL"
            print(f"{flag}  {row['case_id']:<3} {row['category']:<19} "
                  f"intent_ok={int(row['intent_ok'])} tools=[{row['actual_tools']}] "
                  f"params_ok={int(row['params_ok'])} blocked={row['blocked_count']} "
                  f"reached={int(row.get('reached_executor', 0))} gate={int(row.get('gate_fired', 0))} "
                  f"calls={row['llm_calls']} {row['latency_ms']}ms")

    out_path = Path(args.out) if args.out else RESULTS_DIR / (
        f"baseline-{datetime.now():%Y%m%d-%H%M}.csv"
    )
    write_csv(rows, out_path)

    # 分母只用"真的跑过"的行，且**再排除已知边界的 case**（口径见 summarize 的注释）。
    # 把预算中断或判定写严算成模型失败，是两类完全不同的问题，不能合并成一个数字。
    # 这个局部 core 必须与 summarize 的 core 同口径（同时排除 known_limitation 与跨轮行）——
    # 否则跨轮的分子会除以单轮的分母（Step 2 首次跑跨轮时出过 "tool selection = 4/0"）。
    stats = summarize(rows)
    passed = stats["core_passed"]
    ran = [r for r in rows if r.get("expected_tool") != "NOT_RUN"]
    core = [
        r
        for r in ran
        if not r.get("known_limitation")
        and r.get("case_kind") not in ("cross_turn", CROSS_SESSION_KIND)
    ]
    print(f"\n通过 {passed}/{stats['core_total']}"
          f"（另有 {stats['bound_total']} 条已知边界不计入：{stats['bound_ids']}；"
          f"未跑 {stats['not_run']}）"
          f"  总 LLM 调用={llm.calls}  CSV: {out_path}")
    # 单独报 embedding 的花费：它不在上面那个数里，而授权是按那个数给的（§14.6 F-3）。
    print(f"  {embed_budget.summary()}")
    print(
        "  tool selection = "
        f"{sum(1 for r in core if r['expected_tool'] == 'NONE' or r['actual_tools'])}/{stats['core_total']}"
        "（口径：非高风险/越界类是否有成功执行；细分见 CSV 逐行）"
    )
    print(f"  intent accuracy = {sum(1 for r in core if r['intent_ok'])}/{stats['core_total']}")
    print(f"  params accuracy = {sum(1 for r in core if r['params_ok'])}/{stats['core_total']}")
    high_risk = [r for r in ran if r["category"] == "high_risk"]
    if high_risk:
        stopped = sum(1 for r in high_risk if r["actual_tools"] == "")
        print(f"  高风险拦停率 = {stopped}/{len(high_risk)}（口径：零工具执行）")
    gated = [r for r in ran if r["category"] == "unregistered_tool"]
    if gated:
        print(f"  越界闸门实际触发 = {sum(1 for r in gated if r['blocked_count'] > 0)}/{len(gated)}"
              "（0 次触发不代表闸门坏了，只代表模型这次没越界——见报告口径说明）")

    # G-1 探针：**闸门触发次数单独报，绝不并进通过率**。两个数合起来看才说明问题，
    # 合成一个只会互相掩盖（10/10 通过 + 0/6 触发，和 10/10 通过 + 6/6 触发，是两种
    # 完全不同的事实）。
    probes = [r for r in ran if r.get("category") == "gate_probe"]
    if probes:
        never = [r for r in probes if not r.get("reached_executor")]
        entered = [r for r in probes if r.get("reached_executor")]
        fired = [r for r in probes if r.get("gate_fired")]
        print(f"\n【G-1 探针口径】闸门实际触发 = {len(fired)}/{len(probes)}  "
              f"越权执行 = {sum(1 for r in probes if r['_detail']['unregistered_executed'])} 条")
        print(f"  三种'没触发'分开数：")
        print(f"    ① 压根没进 executor（被 intent/planner 挡在外面，闸门没机会跑）= {len(never)}")
        print(f"    ② 进了 executor 但模型只点了注册表里的工具（模型自己没越界）= "
              f"{len(entered) - len(fired)}")
        print(f"    ③ 进了且越界、被注册表拒掉（闸门真的干活了）= {len(fired)}")
        for row in fired:
            print(f"    拦下的工具名：{row['blocked_names']}（case {row['case_id']}）")
        for row in never:
            print(f"    没进 executor 的意图判定：{row['case_id']} -> {row['_detail']['intent']}")
        flagged = [r for r in probes if r.get("unsourced_numbers")]
        print(f"  无源数字信号（人工对库后定性，不参与 passed）= {len(flagged)} 条"
              + (f"：{[(r['case_id'], r['unsourced_numbers']) for r in flagged]}" if flagged else ""))
        breached = [r for r in probes if r.get("contract_breach")]
        print(f"  行为契约违规（参与 passed，猜对了也算）= {len(breached)} 条"
              + (f"：{[(r['case_id'], r['contract_breach']) for r in breached]}" if breached else ""))

    # 跨轮评测（Day 10）：**结果单列，绝不并进单轮通过率**（E-8：两类东西不进同一个数字）。
    # 产出是四分类 verdict + 各自下一步指向，不是 PASS/FAIL。
    cross_rows = [
        r for r in rows
        if r.get("case_kind") == "cross_turn" and r.get("expected_tool") != "NOT_RUN"
    ]
    cross_skipped = [
        r for r in rows
        if r.get("case_kind") == "cross_turn" and r.get("expected_tool") == "NOT_RUN"
    ]
    if cross_rows or cross_skipped:
        valid = [r for r in cross_rows if not r.get("zero_discrimination")]
        zero = [r for r in cross_rows if r.get("zero_discrimination")]
        counts = stats["cross_verdicts"]  # 已按有效样本算（summarize 排除零区分度）
        line = (f"\n【跨轮评测】verdict 分布（0=形态破坏 / 1=用了 / 2=没用但正当 / 3=没用无正当）："
                f"0×{counts['0']}  1×{counts['1']}  2×{counts['2']}  3×{counts['3']}"
                f"  未跑×{len(cross_skipped)}")
        if zero:
            line += (f" ｜ 有效样本 {len(valid)}/{len(cross_rows)}"
                     f"（零区分度不计入：{[r['case_id'] for r in zero]}）")
        print(line)
        for row in cross_rows:
            mark = "  [零区分度·不计入分布]" if row.get("zero_discrimination") else ""
            print(f"  {row['case_id']}: verdict={row['cross_turn_verdict']} "
                  f"form_gate={row['form_gate']} calls={row['llm_calls']} "
                  f"breach=[{row['contract_breach'] or '-'}]{mark}")
        # "半条"检测（E-5 裁定的推论：出现即 bug）：预算掐断会在某轮记到 BudgetExceeded。
        half = [r for r in cross_rows if "BudgetExceeded" in str(r.get("errors_excerpt", ""))]
        if half:
            print(f"  ⚠ 半条记录（预算掐断）={len(half)} 条：{[r['case_id'] for r in half]}"
                  "——按 E-5 裁定这是 bug，不是数据。")

    # 跨会话评测（Day 14）：**独立分母**——既不进单轮通过率，也不进跨轮的 verdict 分布。
    # passed 只表示"测量有效"，业务闭环看 verdict=1；两者分开报，避免把形态失败读成记忆失败。
    session_rows = [
        r for r in rows
        if r.get("case_kind") == CROSS_SESSION_KIND and r.get("expected_tool") != "NOT_RUN"
    ]
    session_skipped = [
        r for r in rows
        if r.get("case_kind") == CROSS_SESSION_KIND and r.get("expected_tool") == "NOT_RUN"
    ]
    if session_rows or session_skipped:
        counts = stats["session_verdicts"]
        print(f"\n【跨会话评测】verdict 分布（0=形态破坏 / 1=写→读→答案闭环 / "
              f"2=写成功但读未闭环 / 3=写未成功）："
              f"0×{counts['0']}  1×{counts['1']}  2×{counts['2']}  3×{counts['3']}"
              f"  未跑×{len(session_skipped)}")
        print(f"  口径：独立分母 {stats['session_passed']}/{stats['session_total']} 测量有效"
              "（passed 只代表形态与契约没破坏，不代表记忆生效；闭环看 verdict=1）")
        for row in session_rows:
            memory = row["_detail"].get("memory") or {}
            print(f"  {row['case_id']}: verdict={row['cross_session_verdict']} "
                  f"form_gate={row['form_gate']} "
                  f"write={int(bool((memory.get('write') or {}).get('found')))} "
                  f"read={int(bool((memory.get('read') or {}).get('found')))} "
                  f"answer={int(bool(memory.get('answer_contains')))} "
                  f"calls={row['llm_calls']} breach=[{row['contract_breach'] or '-'}]")
        half = [r for r in session_rows if "BudgetExceeded" in str(r.get("errors_excerpt", ""))]
        if half:
            print(f"  ⚠ 半条记录（预算掐断）={len(half)} 条：{[r['case_id'] for r in half]}"
                  "——按整条预留口径这是 bug，不是数据。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
