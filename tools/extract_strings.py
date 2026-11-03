"""
Build locales/ui_strings.json - every static user-visible line of the bot (messages, buttons, menus).

    python tools/extract_strings.py

services/i18n.warmup() translates these for all languages after a deploy and stores them, so users
never wait for a first translation. Re-run after changing texts (the bot also translates any new /
dynamic text on first use, so forgetting is harmless).
"""
import ast
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SKIP_DIRS = {"tests", "tools", "__pycache__", "api", "scheduler", "media_cache"}
SKIP_FILES = {"emoji_map.py", "premium_emoji.py", "tg_ui_layer.py", "html_safe.py", "raw_zone.py",
              "i18n.py", "button_style.py", "database.py", "config.py"}
CALLBACK_LIKE = re.compile(r"^[a-z0-9_:\-\.]+$")
TAGS = re.compile(r"</?[a-zA-Z][^<>]*>")


def keep(line: str) -> bool:
    t = TAGS.sub("", line).strip()
    if len(t) < 2 or not any(c.isalpha() for c in t):
        return False
    if CALLBACK_LIKE.match(line.strip()):                    # callback_data, keys, module names
        return False
    if re.match(r"^(https?://|[\w./\\-]+\.(py|json|txt|log|csv|zip))", line.strip()):
        return False
    if re.search(r"[{}]|%s|\\x", line) and not re.search(r"[A-Za-z]{3,} [A-Za-z]{2,}", re.sub(r"\{[^}]*\}", "", line)):
        return False
    # must look like prose / a label: a space, a capital or an emoji
    return bool(re.search(r"\s", t) or t[0].isupper() or re.search(r"[^\x00- ]", line))


def main():
    lines: set[str] = set()
    for f in ROOT.rglob("*.py"):
        if SKIP_DIRS & set(f.relative_to(ROOT).parts) or f.name in SKIP_FILES:
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        doc_nodes = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body \
                    and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant):
                doc_nodes.add(id(n.body[0].value))
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc_nodes:
                for ln in n.value.split("\n"):
                    ln = ln.rstrip()
                    if ln.strip() and keep(ln):
                        lines.add(ln)
    out = ROOT / "locales" / "ui_strings.json"
    out.write_text(json.dumps(sorted(lines), ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"{len(lines)} lines -> {out}")


if __name__ == "__main__":
    sys.exit(main())
