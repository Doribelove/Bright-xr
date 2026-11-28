"""Set the operator's Bailian credentials locally on Lenovo106."""
import getpass
import argparse
import re
import sys


def main():
    import winreg

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace")
    parser.add_argument("--prompt-window",action="store_true")
    args = parser.parse_args()
    if args.prompt_window and not args.workspace:
        raise SystemExit("本机输入框需要指定业务空间。")
    if not args.prompt_window and not sys.stdin.isatty():
        raise SystemExit("请在 106 的交互式 PowerShell 中运行。")
    workspace = (args.workspace or input("百炼北京 Workspace ID: ")).strip().lower()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", workspace):
        raise SystemExit("Workspace ID 应为实际的业务空间标识。")
    if args.prompt_window:
        import tkinter as tk
        from tkinter.simpledialog import askstring
        root=tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        key=askstring("106 · 百炼三路视觉复核",f"北京业务空间 {workspace}\n请输入百炼 API Key，保存到本机用户环境变量。",show="*",parent=root)
        root.destroy()
        if key is None:
            return
    else:
        key = getpass.getpass("百炼 API Key（隐藏输入）: ")
    key=key.strip()
    if not key or not key.isascii() or any(ch.isspace() or not ch.isprintable() for ch in key):
        raise SystemExit("API Key 格式无效。")
    values = {"AGENT_MODEL": "qwen3.8-flash", "AGENT_API_KEY": key,
              "AGENT_CHAT_URL": f"https://{workspace}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"}
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as registry:
        for name, value in values.items():
            winreg.SetValueEx(registry, name, 0, winreg.REG_SZ, value)
    if not args.prompt_window:
        print("已保存到 106 当前用户的环境变量。")


if __name__ == "__main__":
    main()
