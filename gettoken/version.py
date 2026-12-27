"""应用版本号：全项目唯一来源。每次更新都必须在此递增版本号。"""

__version__ = "1.2.0"
VERSION = __version__
APP_NAME = "ChatGPT Token Studio"


def version_text() -> str:
    return f"v{__version__}"
