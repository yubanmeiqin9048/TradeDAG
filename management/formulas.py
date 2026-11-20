"""
公式库管理路由；业务逻辑由独立公式服务承担。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, FastAPI, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field

from app.workbench import WorkbenchRuntime
from contracts.formulas import (
    Formula,
    FormulaDefinition,
    FormulaDiagnostic,
    FormulaError,
    FormulaModel,
    FormulaOutput,
    FormulaPage,
    FormulaPreset,
    FormulaReference,
    FormulaResult,
    FormulaTrial,
    Scalar,
)
from core.formulas import FormulaService


class DraftTrial(FormulaTrial):
    """
    草稿试算不隐式保存当前定义。
    """

    definition: FormulaDefinition = Field(description="本次试算的未保存草稿")


class FormulaValidation(FormulaModel):
    """
    完整校验成功后供界面选择输出。
    """

    outputs: list[FormulaOutput] = Field(description="已通过校验的输出声明")


class ArchiveFormula(FormulaModel):
    """
    归档或恢复可选状态，不删除公式。
    """

    archived: bool = Field(description="是否归档")


class PresetParameters(FormulaModel):
    """
    预设要求完整显式参数。
    """

    parameters: dict[str, Scalar] = Field(description="完整实际参数")


def formula_request_error(exc: RequestValidationError) -> JSONResponse:
    """
    请求结构错误定位声明字段；不回显输入值，声明不在文本内时定位起点。
    """
    error = exc.errors()[0]
    parts = list(error["loc"])
    if parts and parts[0] in {"body", "path", "query"}:
        parts.pop(0)
    if parts and parts[-1] in {"int", "float"}:
        parts.pop()
    field = ".".join(str(part) for part in parts)
    if "kind" in parts:
        message = "输出类型必须是 number（数值）或 signal（信号）。"
    elif "type" in parts:
        message = "参数类型必须是 integer（整数）或 number（数值）。"
    elif "parameters" in parts:
        message = "参数须声明名称、类型、默认值和范围；实际值必须是数值，不能是布尔值或文本。"
    elif error["type"] == "missing":
        message = "缺少必需字段，请补齐声明或明确选定输出。"
    else:
        message = "字段类型、长度或名称无效，或含有不支持的额外字段。"
    diagnostic = FormulaDiagnostic(code="request", message=message, line=1, column=1, field=field)
    return JSONResponse({"detail": message, "diagnostic": diagnostic.model_dump()}, status_code=422)


def install_formula_routes(app: FastAPI, runtime: WorkbenchRuntime) -> None:
    """
    在本机安全层下接入公式资源及带行列的结构化错误。
    """
    router = APIRouter(prefix="/api/formulas")

    def service() -> FormulaService:
        assert runtime.formulas is not None
        return runtime.formulas

    def require_formula(formula_id: UUID) -> Formula:
        try:
            return service().get(formula_id)
        except KeyError:
            raise HTTPException(404, "公式不存在。") from None

    @app.exception_handler(FormulaError)
    async def formula_error(request: Request, exc: FormulaError) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "diagnostic": exc.diagnostic.model_dump()}, status_code=422)

    @router.get("", response_model=FormulaPage)
    def list_formulas(
        offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100), archived: bool = False
    ) -> FormulaPage:
        return service().list_formulas(offset, limit, archived)

    @router.post("/validate", response_model=FormulaValidation)
    def validate_formula(definition: FormulaDefinition) -> FormulaValidation:
        return FormulaValidation(outputs=service().validate(definition))

    @router.post("/trial", response_model=FormulaResult)
    def trial_draft(request: DraftTrial) -> FormulaResult:
        return service().trial_draft(
            request.definition, FormulaTrial(output=request.output, parameters=request.parameters)
        )

    @router.get("/{formula_id}", response_model=Formula)
    def get_formula(formula_id: UUID) -> Formula:
        return require_formula(formula_id)

    @router.put("/{formula_id}", response_model=Formula)
    def save_formula(formula_id: UUID, definition: FormulaDefinition) -> Formula:
        return service().save(formula_id, definition)

    @router.post("/{formula_id}/trial", response_model=FormulaResult)
    def trial_formula(formula_id: UUID, trial: FormulaTrial) -> FormulaResult:
        require_formula(formula_id)
        return service().trial(formula_id, trial)

    @router.patch("/{formula_id}", response_model=Formula)
    def archive_formula(formula_id: UUID, request: ArchiveFormula) -> Formula:
        require_formula(formula_id)
        return service().archive(formula_id, request.archived)

    @router.get("/{formula_id}/references", response_model=list[FormulaReference])
    def references(formula_id: UUID) -> list[FormulaReference]:
        require_formula(formula_id)
        return service().references(formula_id)

    @router.get("/{formula_id}/presets", response_model=list[FormulaPreset])
    def presets(formula_id: UUID) -> list[FormulaPreset]:
        require_formula(formula_id)
        return service().presets(formula_id)

    @router.put("/{formula_id}/presets/{name}", response_model=FormulaPreset)
    def save_preset(
        formula_id: UUID, name: Annotated[str, Path(min_length=1, max_length=100)], request: PresetParameters
    ) -> FormulaPreset:
        require_formula(formula_id)
        return service().save_preset(formula_id, FormulaPreset(name=name, parameters=request.parameters))

    @router.get("/{formula_id}/presets/{name}/parameters", response_model=dict[str, Scalar])
    def copy_preset(formula_id: UUID, name: str) -> dict[str, Scalar]:
        require_formula(formula_id)
        try:
            return service().copy_preset(formula_id, name)
        except KeyError:
            raise HTTPException(404, "预设不存在。") from None

    app.include_router(router)
