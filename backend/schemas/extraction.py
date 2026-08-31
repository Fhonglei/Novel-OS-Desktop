"""从章节正文提取设定的请求与结果。

## 这条链路在规格里的位置

用的是规格 5.2 那条 Agent 链路（`SettingStructurerAgent`，`setting_structuring`
槽位），只把源文本从「用户敲进来的自然语言」换成「某一章已确认的正文」，
仍旧由用户主动发起、结果仍旧只落 candidate。

**不要把它当成规格 5.4。** 5.4 是「用户确认章节后 Memory Agent 自动提取」的
提交后闭环，产出 MemoryPatch，已经由 `services/postcommit_service.py` 实现。
两者源头相似而触发方式和产物都不同：那条是自动的、写 Canon 变更提案；
这条是手动的、写 bible 资产提案。混起来看会以为其中一条是重复实现。

## 为什么单独一个模块

提取的输入是章节，输出是**一组 bible 资产加一组失败说明**，两头都不属于
`schemas/bible.py`（那里是资产自身的契约）也不属于 `schemas/chat.py`
（那里是对话卡片）。塞进任一边都会让那个模块同时承担两种职责。

## 部分成功是这条链路的正常结果，不是异常

`SettingProposalItem.payload` 刻意不在提案阶段校验（见 `schemas/chat.py`
那里的长注释）：Agent 从一段正文里抽取，本来就可能抽不全，而多数资产类型
有必填字段（世界规则要 description、红线要 statement）。但落库入口
`BibleService.create_asset()` 是要校验的。

两者相接的结果就是：一次提取里有的条目能存成提案，有的存不了。若整次失败，
用户连「AI 抽出了什么」都看不到；若静默丢掉存不了的条目，用户会以为
正文里就只有这几条。所以两组都返回，并把失败原因逐条说清——用户可以照着
去手动表单补上那几条。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from schemas.bible import AssetType, AssetView

_DTO = ConfigDict(extra="forbid", protected_namespaces=(), str_strip_whitespace=True)


class ExtractionRequest(BaseModel):
    """提取请求。

    只有一个可选项：限定只提取某一类。设定库浏览器里点「从正文提取」时，
    用户当前正停在某个分类上，只要那一类比给他七类混在一起更贴合意图。
    留空表示不限定，让 Agent 抽出它认为正文里有的所有类型。
    """

    model_config = _DTO

    #: 限定只要这一类。留空 = 不限定。
    target_asset_type: AssetType | None = None


class ExtractionSkip(BaseModel):
    """抽出来了但没能存成提案的一条。

    `payload` 原样带上：用户要照着它去手动表单补录，只给一句「缺字段」
    等于让他重新读一遍正文。
    """

    model_config = _DTO

    asset_type: AssetType
    name: str
    #: 为什么没存下来。中文，说清缺什么（规格 23.1）。
    reason: str
    #: Agent 抽出的原始字段，供用户手动补录时参考。
    payload: dict[str, object] = Field(default_factory=dict)


class ExtractionResult(BaseModel):
    """一次提取的结果。

    `created` 是已经落成 candidate 的提案——它们还**不是** Canon，
    不进生成上下文，要用户在 Canon 确认里逐条拍板（最高原则 17）。
    """

    model_config = _DTO

    chapter_id: str
    chapter_number: int
    #: 已存成待确认提案的资产。
    created: list[AssetView] = Field(default_factory=list)
    #: 抽出来但没能存下的条目，含原因与原始字段。
    skipped: list[ExtractionSkip] = Field(default_factory=list)
    #: Agent 抽取时的疑问。有疑问要问，不替用户填默认值（规格 4.5）。
    open_questions: list[str] = Field(default_factory=list)
    #: 一句给用户看的总结。前端直接显示，不自己拼字符串——
    #: 拼在前端会和后端的口径分叉。
    message: str = ""
