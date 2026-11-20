"""
当前公式、显式参数和单对象试算合同；不包含公式发布版本。
"""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictFloat, StrictInt

Scalar = StrictInt | StrictFloat


class FormulaModel(BaseModel):
    """
    公式边界拒绝未知字段，避免未支持配置被静默忽略。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)


class FormulaParameter(FormulaModel):
    """
    参数范围包含上下界；整数参数不接受小数或布尔值。
    """

    name: str = Field(description="公式中的参数名")
    type: Literal["integer", "number"] = Field(description="整数或有限双精度数值")
    default: Scalar = Field(description="未指定实际参数时使用的默认值")
    minimum: Scalar = Field(description="允许的最小值，包含等号")
    maximum: Scalar = Field(description="允许的最大值，包含等号")


class FormulaOutput(FormulaModel):
    """
    每个输出明确数值或严格 0/1 信号。
    """

    name: str = Field(description="命名输出；末尾单表达式使用唯一声明的输出名")
    kind: Literal["number", "signal"] = Field(description="数值或信号")


class FormulaDefinition(FormulaModel):
    """
    当前可编辑定义；保存前须完整解析文本和参数输出声明。
    """

    name: str = Field(min_length=1, max_length=100, description="公式名称")
    source: str = Field(min_length=1, max_length=20000, description="可读公式文本")
    parameters: list[FormulaParameter] = Field(default_factory=list, description="显式参数约束")
    outputs: list[FormulaOutput] = Field(description="显式输出及类型")


class Formula(FormulaModel):
    """
    稳定身份下只有当前定义；归档保留身份和内容。
    """

    formula_id: UUID = Field(description="公式稳定身份")
    definition: FormulaDefinition = Field(description="当前已保存定义")
    archived: bool = Field(default=False, description="是否从可选公式中归档")
    created_at: AwareDatetime = Field(description="创建时刻，带时区")
    updated_at: AwareDatetime = Field(description="最后修改时刻，带时区")


class FormulaPage(FormulaModel):
    """
    公式列表分页与查询时间。
    """

    items: list[Formula] = Field(description="本页公式")
    total: int = Field(description="符合归档筛选的全部数量")
    updated_at: AwareDatetime = Field(description="查询时刻，带时区")


class FormulaTrial(FormulaModel):
    """
    每次试算明确一个输出；省略的参数使用声明默认值并在结果中返回。
    """

    output: str = Field(description="本次选定的一个输出")
    parameters: dict[str, Scalar] = Field(default_factory=dict, description="本次参数覆盖值")


class FormulaResult(FormulaModel):
    """
    有效常量结果，实际参数完整返回以便核对。
    """

    output: str = Field(description="选定输出")
    kind: Literal["number", "signal"] = Field(description="声明的输出类型")
    value: float = Field(description="未按显示精度舍入的双精度结果")
    parameters: dict[str, Scalar] = Field(description="包含默认值的完整实际参数")


class FormulaPreset(FormulaModel):
    """
    按公式命名的完整显式参数；应用时复制，不保留到预设的动态引用。
    """

    name: str = Field(min_length=1, max_length=100, description="预设名称")
    parameters: dict[str, Scalar] = Field(description="完整实际参数，不隐式补默认值")


class FormulaReference(FormulaModel):
    """
    已保存工作流中的公式使用位置；随公式节点接入时填充。
    """

    workflow_id: UUID = Field(description="引用公式的工作流身份")
    node_id: UUID = Field(description="引用公式的节点身份")
    field: str = Field(description="节点内公式引用字段路径")


class FormulaDiagnostic(FormulaModel):
    """
    行列从 1 开始；声明错误指向引用处，无引用时指向文本起点。
    """

    code: str = Field(description="稳定错误类别")
    message: str = Field(description="中文具体原因")
    line: int = Field(ge=1, description="文本行号，从 1 开始")
    column: int = Field(ge=1, description="文本列号，从 1 开始，按字符计数")
    field: str | None = Field(default=None, description="参数或输出声明字段路径")
    output: str | None = Field(default=None, description="本次选定输出")


class FormulaError(ValueError):
    """
    公式解析、校验及试算失败；不将不可计算误报为信号 0。
    """

    def __init__(self, diagnostic: FormulaDiagnostic) -> None:
        super().__init__(diagnostic.message)
        self.diagnostic = diagnostic
