import pytest

from tests._db_guard import UnsafeTestDatabaseError, assert_safe_test_database

DEV_URL = "postgresql+asyncpg://user:pass@localhost:5432/smartops"


@pytest.mark.parametrize(
    "test_url",
    [
        "postgresql+asyncpg://user:pass@localhost:5432/smartops_test",
        "postgresql+asyncpg://user:pass@localhost:5432/test_db",
        "postgresql+asyncpg://user:pass@localhost:5432/mytest_01",
    ],
)
def test_safe_test_database_configs_pass(test_url: str) -> None:
    assert_safe_test_database(DEV_URL, test_url)


@pytest.mark.parametrize(
    "test_url",
    [
        pytest.param(
            "postgresql+asyncpg://user:pass@localhost:5432/smartops", id="same-as-dev"
        ),
        pytest.param(
            "postgresql+asyncpg://user:pass@localhost:5432/smartops_prod",
            id="no-test-substring",
        ),
        pytest.param(
            "postgresql+asyncpg://user:pass@localhost:5432/smart-ops_test",
            id="illegal-hyphen",
        ),
        pytest.param(
            "postgresql+asyncpg://user:pass@localhost:5432/1test",
            id="illegal-leading-digit",
        ),
        pytest.param(
            "postgresql+asyncpg://user:pass@localhost:5432", id="missing-db-name"
        ),
    ],
)
def test_unsafe_test_database_configs_raise(test_url: str) -> None:
    with pytest.raises(UnsafeTestDatabaseError):
        assert_safe_test_database(DEV_URL, test_url)


def test_same_name_with_test_suffix_raises() -> None:
    # 开发库名本身含 "test" 时，仅能靠相等比较拦下，需单独覆盖。
    url = "postgresql+asyncpg://user:pass@localhost:5432/mytestdb"
    with pytest.raises(UnsafeTestDatabaseError):
        assert_safe_test_database(url, url)
