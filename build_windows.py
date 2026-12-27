"""Reproducible one-file Windows build. Only explicit source/assets are collected."""
from pathlib import Path
import re
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parent

from gettoken.version import __version__ as VERSION


def _inside_rounded(x, y, radius=0.16):
    nearest_x = min(max(x, radius), 1 - radius)
    nearest_y = min(max(y, radius), 1 - radius)
    return (x - nearest_x) ** 2 + (y - nearest_y) ** 2 <= radius ** 2


def _inside_letter(x, y):
    horizontal = 0.265 <= x < 0.735 and 0.28 <= y < 0.41
    vertical = 0.435 <= x < 0.565 and 0.36 <= y < 0.75
    return horizontal or vertical


def _icon_rows(size):
    """自上而下的 RGBA 行：圆角蓝底白 T，4 倍超采样保证边缘平滑。"""
    ink = (37, 99, 235)
    paper = (255, 255, 255)
    samples = 4
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            covered = 0
            red = green = blue = 0
            for sy in range(samples):
                for sx in range(samples):
                    px = (x + (sx + 0.5) / samples) / size
                    py = (y + (sy + 0.5) / samples) / size
                    if not _inside_rounded(px, py):
                        continue
                    covered += 1
                    color = paper if _inside_letter(px, py) else ink
                    red += color[0]
                    green += color[1]
                    blue += color[2]
            if covered:
                row.extend((red // covered, green // covered, blue // covered,
                            covered * 255 // (samples * samples)))
            else:
                row.extend((0, 0, 0, 0))
        rows.append(bytes(row))
    return rows


def _icon_layer(size):
    """ICO 图层：32 位 BGRA、自下而上。"""
    pixels = bytearray()
    for row in reversed(_icon_rows(size)):
        for x in range(size):
            red, green, blue, alpha = row[x * 4:x * 4 + 4]
            pixels.extend((blue, green, red, alpha))
    mask = bytes(((size + 31) // 32) * 4 * size)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0,
                         len(pixels) + len(mask), 0, 0, 0, 0)
    return header + bytes(pixels) + mask


def _png(size):
    import zlib
    raw = b"".join(b"\x00" + row for row in _icon_rows(size))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def make_icon(path):
    # 多尺寸图标：任务栏、Alt+Tab 和大图标视图都能取到清晰尺寸。
    sizes = (16, 24, 32, 48, 64, 128, 256)
    images = [_icon_layer(size) for size in sizes]
    offset = 6 + 16 * len(images)
    entries = bytearray()
    for size, image in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32,
                               len(image), offset)
        offset += len(image)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<HHH", 0, 1, len(images)) + entries + b"".join(images))
    path.with_name("token-brand.png").write_bytes(_png(100))


def version_info_text(version):
    """PyInstaller 版本资源：EXE 属性中显示与应用一致的版本号。"""
    numbers = [int(part) for part in re.findall(r"\d+", version)][:4]
    numbers += [0] * (4 - len(numbers))
    fixed = ", ".join(str(number) for number in numbers)
    name = "ChatGPT Token Studio"
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({fixed}), prodvers=({fixed}), mask=0x3f,
                    flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([
      StringTable('080404B0', [
        StringStruct('CompanyName', '{name}'),
        StringStruct('FileDescription', '{name}'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', 'ChatGPTTokenStudio'),
        StringStruct('OriginalFilename', 'ChatGPTTokenStudio.exe'),
        StringStruct('ProductName', '{name}'),
        StringStruct('ProductVersion', '{version}')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""


def main():
    make_icon(ROOT / "assets" / "token.ico")
    version_file = ROOT / ".build" / "version_info.txt"
    version_file.parent.mkdir(parents=True, exist_ok=True)
    version_file.write_text(version_info_text(VERSION), encoding="utf-8")
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
        "--name", "ChatGPTTokenStudio", "--icon", str(ROOT / "assets" / "token.ico"),
        "--version-file", str(version_file),
        "--add-data", str(ROOT / "assets" / "token.ico") + ";assets",
        "--add-data", str(ROOT / "assets" / "token-brand.png") + ";assets",
        "--add-data", str(ROOT / "assets" / "shandian.png") + ";assets",
        "--collect-all", "playwright", "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / ".build" / "pyinstaller"),
        "--specpath", str(ROOT / ".build"), str(ROOT / "desktop.py"),
    ], cwd=ROOT, check=True)
    (ROOT / "dist" / "使用说明.txt").write_text(
        f"ChatGPT Token Studio v{VERSION}\n\n"
        "1. 双击 ChatGPTTokenStudio.exe，无需安装 Python。\n"
        "2. 选择格式并粘贴卡密，一行一个，支持批量（默认自动识别）：\n"
        "   原格式：账号----密码----2FA密钥\n"
        "   第二类：账号----密码----邮箱密码---2FA密钥\n"
        "   第三类：账号----邮箱密码----密码\n"
        "   第四类：账号----邮箱密码----密码----2FA密钥\n"
        "   三字段有歧义或邮箱密码在前时，请手动选择格式。\n"
        "   支持 mail.com/email.com/gmx.com 邮箱自动取码，email.com 在 mail.com 登录。\n"
        "   卡密含 2FA 时优先点「使用密码继续」提交密码并验证 2FA；\n"
        "   无 2FA 时自动登录邮箱读取验证码。\n"
        "   验证码页面直接弹在首页弹窗时按同样规则处理。\n"
        "3. 确认账号及数量，点击“开始提取”，从上到下依次处理。粘贴不会开始登录。\n"
        "4. 在左侧查看当前步骤；如有额外验证，请在浏览器中手动完成。\n"
        "5. 每项保存成功后从输入框删除，并将邮箱添加到“已完成”框，然后处理下一项。\n"
        "6. 单击已完成邮箱即可打开对应 Token TXT；也可选中后按回车。\n"
        "7. TXT 以邮箱命名，同名时添加序号，不覆盖已有文件。\n"
        "8. 失败或停止时保留未完成卡密，可再次点击开始重试。已完成列表在本次打开期间保留。\n"
        "   界面显示最近一次完整响应，可一键复制或另存为 TXT。\n\n"
        "需要 Windows 10/11 64 位、Microsoft Edge 或 Google Chrome，以及可访问 ChatGPT 的网络。\n"
        "每次使用全新无痕会话，每步随机等待 2–6 秒，登录后至少等待 10 秒。\n"
        "TXT 默认自动保存到用户文档目录下的 ChatGPTTokenStudio，可在界面更改。\n"
        "卡密仅在本次任务内使用，不随 EXE 分发，也不保存到设置。\n"
        "加密会话保存在 %LOCALAPPDATA%\\ChatGPTTokenStudio。\n"
        "Token 和 TXT 包含完整登录凭据，请妥善保管。\n",
        encoding="utf-8-sig",
    )


if __name__ == "__main__":
    main()
