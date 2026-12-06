"""G0–G3 实验的 A1/A2/A3 消融配置与执行模式映射。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

AblationName = Literal["A1", "A2", "A3"]
ABLATION_NAMES: tuple[str, ...] = ("A1", "A2", "A3")


@dataclass(frozen=True, slots=True)
class AblationConfig:
    """三组消融共用的开关；基线模式下所有开关均为关闭状态。"""

    name: str | None = None
    disable_notices: bool = False
    disable_version_filter: bool = False
    disable_citation_verify: bool = False

    def to_trace(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "disable_notices": self.disable_notices,
            "disable_version_filter": self.disable_version_filter,
            "disable_citation_verify": self.disable_citation_verify,
        }


ABLATION_PRESETS: dict[str, AblationConfig] = {
    "A1": AblationConfig(name="A1", disable_notices=True),
    "A2": AblationConfig(name="A2", disable_version_filter=True),
    "A3": AblationConfig(name="A3", disable_citation_verify=True),
}
ABLATION_BASE_MODE: dict[str, str] = {
    "A1": "G2",
    "A2": "G2",
    "A3": "G3",
}
BASE_MODES = frozenset({"AUTO", "G0", "G1", "G2", "G3"})


@dataclass(frozen=True, slots=True)
class ResolvedMode:
    """请求模式解析结果：DB 落库用 execution_mode，Trace/评测用 requested_mode。"""

    execution_mode: str
    requested_mode: str
    ablation: AblationConfig


def resolve_mode(
    mode: str,
    ablation: str | AblationConfig | None = None,
) -> ResolvedMode:
    """将 G0–G3 或 A1–A3 解析成基础执行模式与消融开关。"""

    normalized_mode = (mode or "").strip().upper()
    if isinstance(ablation, AblationConfig):
        config = ablation
    elif isinstance(ablation, str):
        key = ablation.strip().upper()
        if key not in ABLATION_PRESETS:
            raise ValueError(f"不支持的消融配置：{ablation}")
        config = ABLATION_PRESETS[key]
    elif normalized_mode in ABLATION_PRESETS:
        config = ABLATION_PRESETS[normalized_mode]
    else:
        config = AblationConfig()

    if config.name:
        execution_mode = ABLATION_BASE_MODE[config.name]
        requested_mode = config.name
    else:
        if normalized_mode not in BASE_MODES:
            raise ValueError(f"不支持的问答模式：{mode}")
        execution_mode = normalized_mode
        requested_mode = normalized_mode
    return ResolvedMode(
        execution_mode=execution_mode,
        requested_mode=requested_mode,
        ablation=config,
    )
