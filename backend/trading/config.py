import os
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError


class StartupError(Exception):
    pass


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    host: Literal["127.0.0.1"] = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)
    data_dir: Path = Field(default_factory=lambda: default_data_directory(os.environ))
    config_file: Path | None = Field(default=None, exclude=True)
    config_version: Literal[1] = 1
    static_dir: Path = Path(__file__).resolve().parent / "static"
    terminal_path: Path | None = None
    source_token: SecretStr = SecretStr("")
    quote_host: str | None = Field(default=None, min_length=1, max_length=253)
    quote_port: int = Field(default=7709, ge=1, le=65535)


def default_data_directory(environ: Mapping[str, str]) -> Path:
    if sys.platform == "win32":
        return (
            Path(environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
            / "LightweightTrading"
        )
    return (
        Path(environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
        / "lightweight-trading"
    )


def load_settings(
    config_file: Path | None = None, environ: Mapping[str, str] | None = None
) -> Settings:
    env = os.environ if environ is None else environ
    data_dir = (
        Path(env["TRADING_DATA_DIR"])
        if "TRADING_DATA_DIR" in env
        else default_data_directory(env)
    )
    file_path = config_file or Path(
        env.get("TRADING_CONFIG", str(data_dir / "config.toml"))
    )
    values: dict[str, object] = {
        "data_dir": data_dir,
        "config_file": file_path.resolve(),
    }
    try:
        if file_path.is_file():
            local = tomllib.loads(file_path.read_text(encoding="utf-8"))
            if "data_dir" in local or "config_file" in local:
                raise StartupError(
                    "本机配置不能重定向 data_dir 或 config_file，"
                    "请在启动前选择数据目录。"
                )
            values.update(local)
        elif config_file is not None or "TRADING_CONFIG" in env:
            raise StartupError("本机配置文件不存在，请检查配置路径。")
        for name in Settings.model_fields:
            if name in {"config_file", "config_version"}:
                continue
            key = f"TRADING_{name.upper()}"
            if key in env:
                values[name] = env[key]
        return Settings.model_validate(values)
    except ValidationError as exc:
        fields = "、".join(".".join(map(str, e["loc"])) for e in exc.errors())
        raise StartupError(f"部署配置非法，请检查字段：{fields}。") from None
    except (OSError, tomllib.TOMLDecodeError):
        raise StartupError("本机配置无法读取，请检查权限和 TOML 格式。") from None
