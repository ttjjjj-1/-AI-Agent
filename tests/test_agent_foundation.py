"""Day 4 Agent 基础设施：状态契约、Tool 分层、LLM 初始化。

不调用任何真实 LLM API：SDK 用 sys.modules 注入桩模块，配置用假密钥。
"""

import ast
import re
import sys
import typing
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import state as state_module
from app.agent.state import AgentState, new_agent_state
from app.core import llm as llm_module
from app.core.config import Settings
from app.core.enums import DeviceStatus, WorkOrderStatus
from app.core.exceptions import DeviceNotFoundError
from app.core.llm import LLMConfigError, get_llm
from app.schemas.device import DeviceHealthSummary
from app.services import device_service
from app.tools import device_tools
from app.tools.device_tools import get_device_health_summary_tool
from tests import _seed
from tests.conftest import _truncate

# 合成值：只用于验证"密钥不会被回显"，不是任何真实凭据。
FAKE_KEY = "fake-zhipuai-key-for-tests-only"
FAKE_BASE = "https://fake.example.invalid/v4"

LLM_SOURCE = Path(llm_module.__file__).read_text(encoding="utf-8")
STATE_SOURCE = Path(state_module.__file__).read_text(encoding="utf-8")

# 守卫的扫描范围 = app/tools/ 下的全部模块，而不是某一个文件（1C 起）。
TOOLS_DIR = Path(device_tools.__file__).resolve().parent
_FORBIDDEN_PREFIXES = ("app.repositories", "app.models", "app.core.database")
_SQL_KEYWORDS = ("INSERT ", "SELECT ", "UPDATE ", "DELETE FROM ")


def _tool_sources() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(TOOLS_DIR.glob("*.py"))}


def _config_source() -> str:
    return (Path(__file__).parents[1] / "app" / "core" / "config.py").read_text(encoding="utf-8")


@pytest.fixture
async def tool_db(test_schema, test_sessionmaker):
    """提交型工厂：Tool 自开会话，只能看见已 commit 的数据。

    test_schema 只建表、不按用例清理，而本文件的播种是真 commit，会留在测试库里
    影响后续按精确总数断言的用例（init_data 见到任意已存在告警就整体跳过播种），
    所以前后各清一次四张表。
    """
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


@pytest.fixture(autouse=True)
def clear_llm_cache():
    """get_llm 带 lru_cache，注入假配置的用例必须从空缓存开始。"""
    get_llm.cache_clear()
    yield
    get_llm.cache_clear()


async def _seeded_device(factory) -> int:
    async with factory() as session:
        device = await _seed.add_device(session, "AGENT-T-001", DeviceStatus.warning)
        await _seed.add_history(
            session, device.id, hours_ago=1.0, temperature=66.5, pressure=2.25
        )
        await _seed.add_alarm(session, device.id, "E-AGENT-1")
        await _seed.add_work_order(
            session, device.id, "agent work order", WorkOrderStatus.in_progress
        )
        return device.id


# --- Step 1：AgentState ---------------------------------------------------


def test_new_agent_state_provides_every_declared_field():
    state = new_agent_state("A-007 现在怎么样")
    assert set(state) == set(AgentState.__annotations__)
    assert state["user_input"] == "A-007 现在怎么样"
    assert state["intent"] is None
    assert state["device_id"] is None
    assert state["final_answer"] is None


def test_new_agent_state_creates_independent_lists():
    first = new_agent_state("a")
    second = new_agent_state("b")
    first["observations"].append("tool result")
    # 共享同一个 list 会让两次运行互相写入对方的 observation。
    assert second["observations"] == []
    assert first["observations"] is not second["observations"]


def test_state_module_imports_are_whitelisted_stdlib():
    """state.py 的 import 白名单：**精确列举**，不泛化成"任何标准库"。

    `operator` 是 history 的 reducer（`Annotated[list[dict], add]`，
    docs/memory-design.md §2.1）——标准库、不是框架类型；这条守卫防的是
    LangGraph / SQLAlchemy 这类依赖被拖进最底层的契约模块。白名单保持逐项
    列举：新增依赖必须来这行显式登记，而不是"反正也是标准库"。
    """
    modules, _ = _code_facts(STATE_SOURCE)
    # 判据：恰好等于这份清单——多一个、少一个都红
    assert modules == {"operator", "typing"}


# --- Step 2：Tool 层 ------------------------------------------------------


def _code_facts(source: str) -> tuple[set[str], set[str]]:
    """从 AST 取"模块导入了谁"和"调用了哪些属性名"。

    只对代码结构下判断，不扫原始文本：否则 docstring 里提到 app.core.database
    这种解释性文字会被误判成越界，逼得注释写得越来越含糊。
    """
    modules: set[str] = set()
    attributes: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Attribute):
            attributes.add(node.attr)
    return modules, attributes


def test_tool_source_does_not_reach_past_the_service_layer() -> None:
    """结构守卫：Tool 只能经 Service 取数据，不许自己碰 Repository/ORM/SQL。

    **扫 `app/tools/` 下全部模块**，不是只扫 device_tools.py。1C 加了 knowledge_tools.py，
    只扫单文件的守卫对新文件天然失效——而"新文件不在守卫范围内"这件事本身不会有任何提示。
    """
    sources = _tool_sources()
    # 先证明扫描范围不是空的、且确实覆盖了新增的文件，再证明范围内的都合规。
    assert {"device_tools.py", "knowledge_tools.py", "registry.py"} <= set(sources), (
        f"守卫扫到的工具文件与目录实际内容不符：{sorted(sources)}"
    )
    for name, source in sources.items():
        assert _layer_violations(name, source) == []


def test_层守卫认得出越界的工具文件() -> None:
    """上一条的牙：把三类越界各喂一份源码进去，必须各报一条。

    没有这条，上一条绿可能是因为检查函数本身写错了（比如前缀拼错、关键词漏了空格），
    而那正是它最需要起作用的时候。
    """
    cases = {
        "直接 import Repository": "from app.repositories import device_repo\n",
        "自己开数据库会话": "from app.core.database import engine\n",
        "调 execute": "async def t(db):\n    return await db.execute(stmt)\n",
        "调 db.select(...)": "async def t(db):\n    return await db.select(stmt)\n",
        "import select 本身": "from sqlalchemy import select\n",
        "文本里写 SQL": 'await db.execute("SELECT * FROM devices")\n',
    }
    for label, source in cases.items():
        violations = _layer_violations("bad_tools.py", source)
        assert violations, f"{label} 应当被守卫抓出来，实际报了空"


def _layer_violations(name: str, source: str) -> list[str]:
    """返回这个工具模块的越界清单；空列表 = 合规。"""
    modules, attributes = _code_facts(source)
    problems = [f"{name}: 导入越界 {m}" for m in sorted(modules) if m.startswith(_FORBIDDEN_PREFIXES)]
    # `select` / `execute` 有两种出现形态，原守卫只认前一种：
    #   db.select(...)        → ast.Attribute，看得到
    #   from sqlalchemy import select → ast.alias，**看不到**
    # 1C 的"守卫有牙"测试正是因此抓出了这个洞（把 `from sqlalchemy import select` 喂进去
    # 时报空）。自己 import 查询构造函数，正是"绕过 Service 自己拼查询"的第一步。
    reached = attributes | _imported_names(source)
    problems += [f"{name}: 用到了 {a}" for a in sorted(reached & {"execute", "select"})]
    # SQL 关键词只能出现在字符串里，所以这一条必须扫原始文本。
    problems += [f"{name}: 文本里出现 {keyword.strip()!r}" for keyword in _SQL_KEYWORDS if keyword in source]
    return problems


def _imported_names(source: str) -> set[str]:
    """取 `from X import a, b` 里那些**具体名字**。与 `_code_facts` 分开写是因为后者只把
    模块名和属性名两件事返回给多个用例共用，这里要的第三件事不该改动它们的契约。
    """
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names)
    return names


async def test_tool_requires_an_explicit_session_factory():
    """session_factory 无默认值：漏传要立刻 TypeError。

    若给它一个指向全局工厂的默认值，忘记注入的用例会静默读写开发库，
    且测试照样全绿——这类错误看不出来，所以在签名层面就禁止。
    """
    with pytest.raises(TypeError):
        await get_device_health_summary_tool(1)


async def test_tool_delegates_to_device_service(tool_db, monkeypatch):
    device_id = await _seeded_device(tool_db)
    real = device_service.get_device_health_summary
    seen: list[tuple[type, int]] = []

    async def spy(session: AsyncSession, queried_id: int):
        seen.append((type(session), queried_id))
        return await real(session, queried_id)

    monkeypatch.setattr(device_service, "get_device_health_summary", spy)
    await get_device_health_summary_tool(device_id, session_factory=tool_db)

    assert seen == [(AsyncSession, device_id)]


async def test_tool_returns_json_safe_dict_not_orm_or_schema(tool_db):
    device_id = await _seeded_device(tool_db)
    result = await get_device_health_summary_tool(device_id, session_factory=tool_db)

    assert type(result) is dict
    assert set(result) == set(DeviceHealthSummary.model_fields)
    # 枚举必须已落成字符串，否则 observation 无法直接序列化进 Prompt。
    assert result["status"] == "warning"
    assert isinstance(result["status"], str)
    assert not hasattr(result, "_sa_instance_state")


async def test_tool_values_match_service_direct_call(tool_db):
    device_id = await _seeded_device(tool_db)
    async with tool_db() as session:
        expected = (await device_service.get_device_health_summary(session, device_id)).model_dump(
            mode="json"
        )
    assert await get_device_health_summary_tool(device_id, session_factory=tool_db) == expected


@pytest.mark.parametrize("device_id", [0, -1])
async def test_tool_does_not_prevalidate_device_id(tool_db, device_id):
    """非正数 id 不在 Tool 层拦截，而是交给 Service：错误类型必须是领域异常。

    若 Tool 里还留着 Field(ge=1)，这里会得到 ValidationError 而不是
    DeviceNotFoundError——断言异常类型就等于断言校验没有发生在这一层。
    """
    with pytest.raises(DeviceNotFoundError):
        await get_device_health_summary_tool(device_id, session_factory=tool_db)


async def test_tool_propagates_not_found_without_connection_details(tool_db):
    with pytest.raises(DeviceNotFoundError) as exc_info:
        await get_device_health_summary_tool(999999, session_factory=tool_db)
    message = str(exc_info.value)
    assert "Device not found" in message
    for leak in ("postgresql", "asyncpg", "@", "5432"):
        assert leak not in message


# --- Step 3 & 4：LLM 封装与配置 -------------------------------------------


def test_api_key_field_is_optional_secretstr():
    field = Settings.model_fields["zhipuai_api_key"]
    assert field.default is None
    assert SecretStr in typing.get_args(field.annotation)
    assert Settings.model_fields["llm_model"].default == "glm-4-plus"
    assert Settings.model_fields["zhipuai_api_base"].default.startswith("https://")


def test_secretstr_hides_key_in_repr():
    settings = Settings(zhipuai_api_key=FAKE_KEY)
    assert FAKE_KEY not in repr(settings)
    assert FAKE_KEY not in str(settings)


def _fake_settings(api_key: SecretStr | None) -> SimpleNamespace:
    # Day 8 起 get_llm() 还要读三个时间上界，桩配置必须跟着契约走。
    return SimpleNamespace(
        zhipuai_api_key=api_key,
        zhipuai_api_base=FAKE_BASE,
        llm_connect_timeout_s=5.0,
        llm_read_timeout_s=60.0,
        llm_max_retries=1,
    )


@pytest.mark.parametrize("api_key", [None, SecretStr("")])
async def test_get_llm_fails_closed_when_key_missing(monkeypatch, api_key, caplog):
    monkeypatch.setattr(llm_module, "get_settings", lambda: _fake_settings(api_key))
    with pytest.raises(LLMConfigError) as exc_info:
        get_llm()
    # 空串同样算未配置：放一个必然 401 的客户端出去，比当场报错更难定位。
    assert FAKE_KEY not in str(exc_info.value)
    assert FAKE_BASE not in str(exc_info.value)
    assert FAKE_KEY not in caplog.text


async def test_missing_sdk_reports_module_name_only(monkeypatch):
    monkeypatch.setattr(llm_module, "get_settings", lambda: _fake_settings(SecretStr(FAKE_KEY)))
    # sys.modules 中置 None 会让 import 抛 ImportError，与本机是否装了 openai 无关。
    monkeypatch.setitem(sys.modules, "openai", None)
    with pytest.raises(LLMConfigError) as exc_info:
        get_llm()
    assert "openai" in str(exc_info.value)
    assert FAKE_KEY not in str(exc_info.value)
    assert FAKE_BASE not in str(exc_info.value)


async def test_get_llm_is_the_only_construction_point(monkeypatch):
    """注入 SDK 桩：验证 get_llm 把配置原样传给客户端，且不发起网络请求。"""
    calls: list[dict] = []

    class StubClient:
        def __init__(self, **kwargs: object) -> None:
            calls.append(kwargs)

    monkeypatch.setattr(llm_module, "get_settings", lambda: _fake_settings(SecretStr(FAKE_KEY)))
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=StubClient))

    client = get_llm()

    assert isinstance(client, StubClient)
    assert calls[0]["api_key"] == FAKE_KEY
    assert calls[0]["base_url"] == FAKE_BASE
    # Day 8：时间上界必须由 get_llm 传给客户端，否则三项配置就是装饰品
    assert {"timeout", "max_retries"} <= set(calls[0])
    assert get_llm() is client  # lru_cache：同一进程复用同一个客户端


def test_llm_layer_contains_no_hardcoded_credentials():
    for source in (LLM_SOURCE, _config_source()):
        assert "sk-" not in source
        assert re.search(r"api_key\s*=\s*[\"']", source) is None
    for source in (LLM_SOURCE, _config_source()):
        assert "print(" not in source
    assert "logger" not in LLM_SOURCE


# --- 依赖边界：未安装 openai 时 app.core.llm 仍可导入 ----------------------


def test_sdk_import_is_lazy():
    """openai 只在函数体内导入：本机没装这个包时 app.core.llm 仍需可导入。"""
    tree = ast.parse(LLM_SOURCE)
    top_level = {n.module for n in tree.body if isinstance(n, ast.ImportFrom) and n.module}
    all_imports = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert "openai" not in top_level
    assert "openai" in all_imports
