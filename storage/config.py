"""
新基线的配置和数据库身份，独立于旧 TOML 与旧 Alembic 版本链。
"""

FORMAT_ID = "local-trading-sqlite"
CONFIGURATION_VERSION = 1
DATABASE_VERSION = 11
CONFIGURATION_FILE = "config.toml"
DATABASE_FILE = "trading.sqlite3"
REINITIALIZE = "请保留原目录，选择新的空数据目录并重新初始化配置和数据库；旧格式不能导入。"
