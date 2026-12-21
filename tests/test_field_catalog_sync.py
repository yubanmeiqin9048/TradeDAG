from api.application import field_catalog_contract
from api.workflows import field_catalog
from factors.language import CURRENT, FACTS, HISTORY, POSITION
from scheduler.fields import (
    BUILTIN_EXPRESSION_FIELD_MAP,
    EVENT_FIELD_SPECS,
    MARKET_FIELD_SPECS,
    OPEN_ORDER_FIELD_SPECS,
    POSITION_FIELD_SPECS,
    SORT_FIELD_SPECS,
    SOURCE_FIELD_SPECS,
    TRADE_FIELD_SPECS,
    UNIT_FIELD_SPECS,
    WATCHLIST_FIELD_SPECS,
)


def test_field_catalog_endpoint_matches_backend_contract() -> None:
    response = field_catalog().model_dump(mode="json")
    assert response == field_catalog_contract()


def test_market_field_tokens_exist_in_formula_language() -> None:
    supported_tokens = set(HISTORY) | set(CURRENT) | set(FACTS)
    missing = [spec.expression_token for spec in MARKET_FIELD_SPECS if spec.expression_token not in supported_tokens]
    assert not missing, f"行情静态字段表达式标识符未在 factors/language.py 中注册: {missing}"


def test_non_market_static_fields_registered_for_expressions() -> None:
    non_market = (
        *SOURCE_FIELD_SPECS,
        *WATCHLIST_FIELD_SPECS,
        *UNIT_FIELD_SPECS,
        *POSITION_FIELD_SPECS,
        *TRADE_FIELD_SPECS,
        *OPEN_ORDER_FIELD_SPECS,
        *SORT_FIELD_SPECS,
        *EVENT_FIELD_SPECS,
    )
    unmapped = [
        f"{spec.namespace}:{spec.field}({spec.expression_token})"
        for spec in non_market
        if spec.expression_token not in BUILTIN_EXPRESSION_FIELD_MAP and spec.expression_token not in POSITION
    ]
    assert not unmapped, f"静态业务字段未注册到表达式变量或语言持仓表: {unmapped}"
