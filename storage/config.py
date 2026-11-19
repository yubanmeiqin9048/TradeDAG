"""
新基线的配置和数据库身份，独立于旧 TOML 与旧 Alembic 版本链。
"""

FORMAT_ID = "local-trading-sqlite"
CONFIGURATION_VERSION = 1
DATABASE_VERSION = 14
CONFIGURATION_FILE = "config.toml"
DATABASE_FILE = "trading.sqlite3"
REINITIALIZE = "请保留原目录并核对账户、文件和受支持版本；不能以重新初始化替代现场核对。"
