"""Explicit, read-only release check."""
import json
import re
from urllib.request import urlopen

from core.storage import VERSION


def latest_message():
    with urlopen("https://api.github.com/repos/201Ai/AutoClicker/releases/latest", timeout=6) as response:
        tag = json.loads(response.read(262144))["tag_name"]
    if not isinstance(tag, str) or not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("版本号无效")
    latest = tag.removeprefix("v")
    if tuple(map(int, latest.split("."))) > tuple(map(int, VERSION.split("."))):
        return f"发现正式版 v{latest}，可前往项目主页下载。"
    return f"当前版本无需更新。最新正式版为 v{latest}。"
