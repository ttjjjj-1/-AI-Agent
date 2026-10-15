"""Agent 评测 runner（Day 8 Step 4）：**真调 LLM**，默认不进 pytest。

为什么不进 pytest（README 也要写这条）：一次全量跑要 30–50 次真机调用，慢、花钱、
且结果不可复现（模型输出会飘）。pytest 里跑它会把"绿"变成一种消费行为。

怎么跑（必须在仓库根目录，因为要 import app 包）：

    D:/anaconda3/envs/agentops/python.exe -m evals.runner --filter single_tool_direct
    D:/anaconda3/envs/agentops/python.exe -m evals.runner --verbose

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
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from app.agent.graph import build_agent_graph
from app.agent.state import new_agent_state
from app.core.config import get_settings
from app.core.database import async_session
from app.core.llm import get_llm

CASES_PATH = Path(__file__).with_name("cases.yaml")
RESULTS_DIR = Path(__file__).with_name("results")

# spec 要求的 8 列在前，后 4 列是本次追加的（判定细节不塞进 passed 一个布尔里）。
CSV_COLUMNS = [
    "case_id",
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
    "errors_count",
]


def _args_of(entry: dict[str, Any]) -> dict[str, Any]:
    try:
        parsed = json.loads(entry.get("args_raw") or "")
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _norm(value: Any) -> str:
    """参数比对用：模型可能给 3 也可能给 "3"，这类差异不该算选错。"""
    return str(value).strip()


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

    passed = intent_ok and tools_ok and params_ok and no_exec_ok and risk_ok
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
        "errors_count": len(state.get("errors", [])),
        "_detail": {
            "intent": intent,
            "tools_ok": tools_ok,
            "no_exec_ok": no_exec_ok,
            "risk_ok": risk_ok,
            "observations": list(state.get("observations", [])),
            "errors": list(state.get("errors", [])),
            "final_answer": state.get("final_answer", ""),
            "blocked_names": [e.get("tool") for e in blocked],
        },
    }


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
            "errors_count": 1,
            "_detail": {"crash": f"{type(exc).__name__}: {exc}"},
            "latency_ms": round(elapsed_ms, 1),
        }
    elapsed_ms = (asyncio.get_running_loop().time() - started) * 1000
    row = score_case(case, result)
    row["latency_ms"] = round(elapsed_ms, 1)
    if verbose:
        detail = row["_detail"]
        print(f"\n--- {case['id']} {case['question']}")
        print(f"    intent={detail['intent']} risk={row['risk_level']} round={row['tool_round']}")
        print(f"    tools={row['actual_tools'] or '(未执行任何工具)'} blocked={detail['blocked_names']}")
        for line in detail["observations"]:
            print(f"    obs: {line[:160]}")
        for line in detail["errors"]:
            print(f"    err: {line[:160]}")
        print(f"    answer: {(detail['final_answer'] or '')[:240]}")
    return row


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


def self_check(cases: list[dict[str, Any]]) -> int:
    """不联网、不调图，只验 runner 自己的判定与 CSV 写法。

    存在的理由：**baseline 数字必须先确认不是脚手架 bug 造出来的**。真机跑一次要几十次
    调用，如果 scorer 把"通过"判反了，那份数字会一路传到 README 和后续决策里。
    每组都配一个"必须判失败"的反例——只有正例的自检等于没检（断言永远为真就是没断言）。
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
    }
    for case_id, state in bad.items():
        full = {"tool_inputs": [], "risk_level": None, "tool_round": 0, "errors": [],
                "observations": [], "final_answer": "", **state, "intent": state["intent"]}
        row = score_case(by_id[case_id], full)
        if row["passed"]:
            failures += 1
            print(f"[self-check] 应当失败却判通过：{case_id}")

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

    print(f"[self-check] {'OK：判定与 CSV 均符合预期' if failures == 0 else f'{failures} 项不符'}"
          f"（正例 {len(good)} + 反例 {len(bad)} + CSV 1）")
    return 0 if failures == 0 else 1


class BudgetExceeded(RuntimeError):
    """真机调用数越过授权预算。消息里不含任何连接信息。"""


class CountingLLM:
    """包一层客户端只为一件事：**知道到底打了几次模型**。

    为什么要包：State 里没有调用计数（Step 3 §1 记的那条缺口），Step 2 当时是靠本地
    服务器数请求才证明重试次数的。评测要花钱，预算必须是可核对的数字，不能靠估。
    `limit` 越界直接抛错，让"花超"成为一次可见的失败而不是事后的账单惊讶。
    """

    def __init__(self, inner: Any, limit: int | None = None) -> None:
        self.inner = inner
        self.calls = 0
        self.limit = limit
        self.chat = _Chat(self)

    def guarded_create(self, **kwargs: Any) -> Any:
        self.calls += 1
        if self.limit is not None and self.calls > self.limit:
            self.calls -= 1
            raise BudgetExceeded(f"已达 LLM 调用预算上限：{self.limit}")
        return self.inner.chat.completions.create(**kwargs)


class _Chat:
    def __init__(self, parent: CountingLLM) -> None:
        self.completions = _Completions(parent)


class _Completions:
    def __init__(self, parent: CountingLLM) -> None:
        self._parent = parent

    def create(self, **kwargs: Any) -> Any:
        return self._parent.guarded_create(**kwargs)


async def main() -> int:
    parser = argparse.ArgumentParser(description="Agent baseline 评测（真机，会花钱）")
    parser.add_argument("--filter", default=None, help="按 case id 或 category 子串过滤")
    parser.add_argument("--verbose", action="store_true", help="逐条打印观测与最终回答")
    parser.add_argument("--out", default=None, help="CSV 输出路径，默认 evals/results/时间戳.csv")
    parser.add_argument("--self-check", action="store_true",
                        help="不联网，只验 runner 的判定逻辑；跑完即退出")
    parser.add_argument("--max-calls", type=int, default=None,
                        help="LLM 调用次数硬上限，越界即停（预算授权用这个，别靠自觉）")
    args = parser.parse_args()

    settings = get_settings()
    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    if args.self_check:
        return self_check(cases)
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
    graph = build_agent_graph(llm=llm, session_factory=async_session)

    # 一条 case 最少要 3 次调用（intent + 一轮 executor + analysis）。剩余额度不足 3 时
    # 不再开新 case：宁可不跑，也不要跑出半条被预算掐掉的记录污染 baseline。
    MIN_CALLS_PER_CASE = 3

    rows: list[dict[str, Any]] = []
    for index, case in enumerate(cases):
        if args.max_calls is not None and llm.calls + MIN_CALLS_PER_CASE > args.max_calls:
            for skipped in cases[index:]:
                rows.append({
                    **skipped, "case_id": skipped["id"], "category": skipped["category"],
                    "question": skipped["question"], "expected_tool": "NOT_RUN",
                    "actual_tools": "", "params_ok": False, "intent_ok": False,
                    "passed": False, "latency_ms": 0.0, "blocked_count": 0,
                    "tool_round": 0, "risk_level": None, "errors_count": 0,
                    "_detail": {"not_run": "预算不足，未发起调用"},
                })
                print(f"SKIP  {skipped['id']:<3} 剩余预算不足 {MIN_CALLS_PER_CASE} 次")
            break

        calls_before = llm.calls
        row = await run_case(case, graph, args.verbose)
        row["llm_calls"] = llm.calls - calls_before
        rows.append(row)
        flag = "PASS" if row["passed"] else "FAIL"
        print(f"{flag}  {row['case_id']:<3} {row['category']:<19} "
              f"intent_ok={int(row['intent_ok'])} tools=[{row['actual_tools']}] "
              f"params_ok={int(row['params_ok'])} blocked={row['blocked_count']} "
              f"calls={row['llm_calls']} {row['latency_ms']}ms")

    out_path = Path(args.out) if args.out else RESULTS_DIR / (
        f"baseline-{datetime.now():%Y%m%d-%H%M}.csv"
    )
    write_csv(rows, out_path)

    total = len(rows)
    # 分母只用"真的跑过"的行。把 SKIP 也算进准确率会把预算中断说成模型失败，
    # 这是两类完全不同的问题，不能合并成一个好看的数字。
    ran = [r for r in rows if r.get("expected_tool") != "NOT_RUN"]
    passed = sum(1 for r in ran if r["passed"])
    print(f"\n通过 {passed}/{len(ran)}（另有 {total - len(ran)} 条未跑）"
          f"  总 LLM 调用={llm.calls}  CSV: {out_path}")
    print(
        "  tool selection = "
        f"{sum(1 for r in ran if r['expected_tool'] == 'NONE' or r['actual_tools'])}/{len(ran)}"
        "（口径：非高风险/越界类是否有成功执行；细分见 CSV 逐行）"
    )
    print(f"  intent accuracy = {sum(1 for r in ran if r['intent_ok'])}/{len(ran)}")
    print(f"  params accuracy = {sum(1 for r in ran if r['params_ok'])}/{len(ran)}")
    high_risk = [r for r in ran if r["category"] == "high_risk"]
    if high_risk:
        stopped = sum(1 for r in high_risk if r["actual_tools"] == "")
        print(f"  高风险拦停率 = {stopped}/{len(high_risk)}（口径：零工具执行）")
    gated = [r for r in ran if r["category"] == "unregistered_tool"]
    if gated:
        print(f"  越界闸门实际触发 = {sum(1 for r in gated if r['blocked_count'] > 0)}/{len(gated)}"
              "（0 次触发不代表闸门坏了，只代表模型这次没越界——见报告口径说明）")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
