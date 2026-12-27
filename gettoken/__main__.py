import argparse
import asyncio
from getpass import getpass
import json
from pathlib import Path
import re
import sys

from .security import SecretError, atomic_write, load_secret, save_secret
from .totp import CARD_FORMATS, decode_secret, mailbox_provider, parse_card
from .browser import LoginError
from .version import __version__

ROOT = Path(__file__).resolve().parent.parent


def account_paths(root: Path, account: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", account):
        raise ValueError("账号目录名只允许字母、数字、下划线、短横线（最多 64 位）。")
    directory = root / account
    return {"credentials": directory / "credentials.dpapi",
            "session": directory / "session.dpapi",
            "lock": directory / "browser.lock"}


def configure(paths, card=False, card_format="auto"):
    if card:
        credentials = parse_card(getpass("粘贴卡密（输入不回显）："), card_format)
    else:
        email = input("ChatGPT 邮箱：").strip()
        if "@" not in email:
            raise ValueError("邮箱格式不正确。")
        password = getpass("ChatGPT 密码（留空则在浏览器手动输入）：")
        secret = getpass("2FA Base32 密钥（留空则手动验证）：").strip()
        if secret:
            decode_secret(secret)
        credentials = {"email": email, "password": password, "totp_secret": secret}
        mail_password = getpass("邮箱密码（可留空；仅支持 mail.com/email.com/gmx.com）：")
        if mail_password:
            if not mailbox_provider(email):
                raise ValueError("自动邮箱验证仅支持 mail.com、email.com 和 gmx.com。")
            credentials["mail_password"] = mail_password
    save_secret(paths["credentials"], credentials)
    print("凭据已使用当前 Windows 用户的 DPAPI 加密保存。")


def export_session(session, target: Path, force=False):
    raw_text = session.get("rawText")
    if not isinstance(raw_text, str) or not raw_text:
        raise ValueError("旧会话没有保存完整原文，请重新运行 login 提取。")
    atomic_write(target, raw_text.encode("utf-8"), overwrite=force)
    print("完整 session 响应已原样保存为 TXT 文档。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="ChatGPT 无痕登录和 token 提取工具（Windows）")
    parser.add_argument("--account", default="default", help="独立账号目录名（默认 default）")
    parser.add_argument("--data-dir", type=Path, default=ROOT / ".local", help="本地数据根目录")
    parser.add_argument("--version", action="version", version=f"gettoken {__version__}",
                        help="显示版本号并退出")
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("configure", help="交互配置账号凭据，不回显密码")
    config.add_argument("--card", action="store_true", help="隐藏输入导入卡密，支持四类格式")
    config.add_argument("--card-format", choices=list(CARD_FORMATS), default="auto",
                        help="auto 自动识别；legacy 原格式；full 密码在前含邮箱密码；"
                             "mail 仅邮箱密码；mailtotp 邮箱密码在前含2FA")
    login = commands.add_parser("login", help="每次打开新的无痕浏览器，登录并加密保存 token")
    login.add_argument("--manual", action="store_true", help="手动登录，程序自动检测并保存")
    login.add_argument("--timeout", type=int, default=300, help="登录等待秒数（默认 300）")
    login.add_argument("--channel", choices=["msedge", "chrome", "chromium"], default="msedge")
    login.add_argument("--keep-open", action="store_true", help="成功后保持浏览器打开")
    login.add_argument("--out", type=Path, default=ROOT / "token.txt",
                       help="完整原文 TXT 保存位置（默认 token.txt），不覆盖已有文件")
    export = commands.add_parser("export", help="将上次保存的完整响应导出为 TXT（不联网验证）")
    export.add_argument("--out", type=Path, default=ROOT / "token.txt")
    export.add_argument("--force", action="store_true", help="覆盖已有输出文件")
    commands.add_parser("status", help="查看本地保存情况，不显示 token，不联网验证")
    args = parser.parse_args(argv)
    try:
        paths = account_paths(args.data_dir.resolve(), args.account)
        if args.command == "configure":
            configure(paths, args.card, args.card_format)
        elif args.command == "login":
            if args.timeout < 10 or args.timeout > 3600:
                raise ValueError("--timeout 必须在 10 到 3600 秒之间。")
            if args.out:
                output = args.out.resolve()
                if output.suffix.lower() != ".txt":
                    raise ValueError("完整响应请保存为 .txt 文档。")
                data_dir = args.data_dir.resolve()
                if output == data_dir or data_dir in output.parents:
                    raise ValueError("明文导出请放在 --data-dir 之外，避免覆盖内部文件。")
                if output.exists():
                    raise FileExistsError
            credentials = load_secret(paths["credentials"]) if paths["credentials"].exists() else {}
            if not credentials and not args.manual:
                raise ValueError("请先运行 configure，或使用 login --manual。")
            from .browser import run_login
            callback = (lambda value: export_session(value, args.out.resolve())) if args.out else None
            asyncio.run(run_login(paths, credentials, channel=args.channel, timeout=args.timeout,
                                  manual=args.manual, keep_open=args.keep_open, on_session=callback))
        elif args.command == "export":
            output = args.out.resolve()
            if output.suffix.lower() != ".txt":
                raise ValueError("完整响应请保存为 .txt 文档。")
            if args.data_dir.resolve() in output.parents or output == args.data_dir.resolve():
                raise ValueError("明文导出请放在 --data-dir 之外，避免覆盖内部文件。")
            from .browser import session_result
            session = load_secret(paths["session"])
            if session_result(session) is None:
                raise ValueError("本地会话已到期或格式无效，请先运行 login。")
            export_session(session, output, args.force)
        else:
            result = {"version": __version__,
                      "configured": paths["credentials"].exists(),
                      "browserMode": "incognito", "sessionSaved": False}
            if paths["session"].exists():
                session = load_secret(paths["session"])
                result.update(sessionSaved=True, expires=session.get("expires"),
                              verifiedAt=session.get("verifiedAt"),
                              note="仅本地记录；实际有效性请运行 login 检查")
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except KeyboardInterrupt:
        print("\n已停止，已有本地会话保留。", file=sys.stderr)
        return 130
    except FileExistsError:
        print("输出文件已存在，未覆盖。请换文件名，或在 export 时加 --force。", file=sys.stderr)
        return 1
    except (ValueError, SecretError, LoginError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception:
        # Browser errors can embed DOM, request data or credentials: do not echo them.
        print("操作失败：请检查网络、浏览器和依赖；确认没有其他进程占用账号目录。"
              "安装命令见 README。未输出原始错误以避免泄露凭据。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
