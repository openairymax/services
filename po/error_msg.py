#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later OR Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 SPHARX Ltd.
"""error_msg.py — 从 [SC] 错误码契约生成消息映射表与 gettext 目录

唯一数据源是 kernel/include/uapi/linux/airymax/error.h：每条
`#define AIRY_* <数值> /* 英文说明 */` 生成一条 {code, msgid, text}。
msgid 取错误码符号名，因此 .po 的键与契约一一对应，翻译不必理解数值
分段；运行时 airy_strerror() 先用 dgettext 查目录，未装目录时回退到
本表里的英文源文，任何部署形态都有可读文本。

手写副本会与契约分叉：改了错误码却忘记同步消息，用户看到的是旧语义。
因此映射表与模板都由本工具生成并签入，--check 重新生成后逐字比对，
任何漂移直接判负。

用法:
    python3 services/po/error_msg.py --check
    python3 services/po/error_msg.py --gen

选项:
    --root DIR       服务子仓根（默认：本脚本上一级）
    --header PATH    错误码头（默认：<服务子仓>/../kernel/.../error.h）
    --po-dir DIR     消息目录目录（默认：<服务子仓>/po）

退出码: 0 通过；1 检查失败；2 用法或输入错误。
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2

DOMAIN = "airymaxos"
POT_NAME = "airymaxos.pot"

# 契约头里成功码只有数值没有注释。补一条英文源文，避免生成器为单行
# 特判；新增无注释条目必须在此登记，否则生成直接失败。
FALLBACK_TEXT = {
    "AIRY_EOK": "Success",
}

DEFINE_RE = re.compile(
    r"^#define[ \t]+(AIRY_[A-Z0-9_]+)[ \t]+((?:0[xX])?[0-9]+)"
    r"(?:[ \t]*/\*[ \t]*(.*?)[ \t]*\*/)?[ \t]*$"
)
QUOTED_RE = re.compile(r'^"(.*)"\s*$')

TABLE_HEAD = """\
// SPDX-License-Identifier: AGPL-3.0-or-later OR Apache-2.0
/*
 * Copyright (c) 2025-2026 SPHARX Ltd. All Rights Reserved.
 *
 * error_msg_table.c — 错误码到消息标识的映射表（自动生成，请勿手改）
 *
 * 唯一数据源：kernel/include/uapi/linux/airymax/error.h [SC]
 * 生成器：services/po/error_msg.py
 * 重新生成：python3 services/po/error_msg.py --gen
 *
 * 错误码或注释变更后必须重新生成；ci/gates/i18n.sh 比对签入产物，
 * 漂移即判负，避免消息目录与 [SC] 契约各说各话。
 */
#include <stddef.h>

#include "error_msg_int.h"

struct airy_err_msg {
\tunsigned int code;
\tconst char *msgid;
\tconst char *text;
};

static const struct airy_err_msg g_err_msgs[] = {
"""

TABLE_TAIL = """\
};

static const struct airy_err_msg *find_msg(unsigned int code)
{
\tsize_t i;

\tfor (i = 0; i < sizeof(g_err_msgs) / sizeof(g_err_msgs[0]); i++) {
\t\tif (g_err_msgs[i].code == code)
\t\t\treturn &g_err_msgs[i];
\t}

\treturn NULL;
}

const char *airy_err_msgid(unsigned int code)
{
\tconst struct airy_err_msg *msg = find_msg(code);

\treturn msg != NULL ? msg->msgid : NULL;
}

const char *airy_err_text(unsigned int code)
{
\tconst struct airy_err_msg *msg = find_msg(code);

\treturn msg != NULL ? msg->text : NULL;
}
"""

POT_HEAD = """\
# AirymaxOS 错误消息模板（gettext 域 airymaxos）。
# 自动生成，请勿手改；重新生成：
#   python3 services/po/error_msg.py --gen
# 唯一数据源：kernel/include/uapi/linux/airymax/error.h [SC]
#, fuzzy
msgid ""
msgstr ""
"Project-Id-Version: AirymaxOS 0.0.5\\n"
"Report-Msgid-Bugs-To: wangliren@spharx.cn\\n"
"Content-Type: text/plain; charset=UTF-8\\n"
"Content-Transfer-Encoding: 8bit\\n"
"X-Generator: error_msg.py\\n"

#. Unknown error code
msgid "Unknown error"
msgstr ""

"""


class InputError(Exception):
    """契约头不可读取或内容不满足生成前提。"""


@dataclass(frozen=True)
class ErrMsg:
    code: int
    name: str
    text: str


def default_root() -> Path:
    """服务子仓根：本脚本位于 <服务子仓>/po/。"""
    return Path(__file__).resolve().parents[1]


def default_header(root: Path) -> Path:
    return root.parent / "kernel/include/uapi/linux/airymax/error.h"


def def_conflict(name: str, literal: str, code: int, names: dict[str, int],
                 codes: dict[int, str]) -> str | None:
    if code > 0xFFFFFFFF:
        return f"{name} 数值超出 32 位无符号：{literal}"
    if name in names:
        return f"{name} 重复定义"
    if code in codes:
        return f"{name} 与 {codes[code]} 数值相同：{code}"
    return None


def take_define(match: re.Match[str], names: dict[str, int],
                codes: dict[int, str]) -> tuple[ErrMsg | None, str | None]:
    """把一条 #define 转成条目；越界、重复与缺注释在这里判。

    判定与登记分开：登记只在全部检查通过后发生，半条坏数据不会污染去重表。
    """
    name, literal, desc = match.groups()
    code = int(literal, 0)
    problem = def_conflict(name, literal, code, names, codes)
    if problem:
        return None, problem
    text_desc = (desc or "").strip() or FALLBACK_TEXT.get(name, "")
    if not text_desc:
        return None, f"{name} 缺少注释且未登记英文源文"
    names[name] = code
    codes[code] = name
    return ErrMsg(code, name, text_desc), None


def collect_defs(text: str) -> tuple[list[ErrMsg], list[str]]:
    entries: list[ErrMsg] = []
    names: dict[str, int] = {}
    codes: dict[int, str] = {}
    problems: list[str] = []

    for raw in text.splitlines():
        match = DEFINE_RE.match(raw.strip())
        if not match:
            continue
        entry, problem = take_define(match, names, codes)
        if problem:
            problems.append(problem)
        elif entry is not None:
            entries.append(entry)
    return entries, problems


def parse_header(path: Path) -> list[ErrMsg]:
    """按头文件顺序收集错误码，拒绝重复、缺注释与非法数值。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"错误码头不可读取：{path}（{exc}）") from exc

    entries, problems = collect_defs(text)
    if problems:
        raise InputError("；".join(problems))
    if not entries:
        raise InputError(f"未解析到任何错误码：{path}")
    return entries


def c_string(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def render_entry(entry: ErrMsg) -> list[str]:
    """一行放得下就一行，否则把说明折到续行，保持 80 列以内。"""
    one = f'\t{{ {entry.code}u, "{entry.name}", "{c_string(entry.text)}" }},'
    if len(one) <= 79:
        return [one]

    two = [
        f'\t{{ {entry.code}u, "{entry.name}",',
        f'\t  "{c_string(entry.text)}" }},',
    ]
    if len(two[1]) > 79:
        raise InputError(f"{entry.name} 的说明过长，无法在 80 列内排版")
    return two


def render_table(entries: list[ErrMsg]) -> str:
    lines = TABLE_HEAD.splitlines()
    for entry in entries:
        lines.extend(render_entry(entry))
    lines.extend(TABLE_TAIL.splitlines())
    return "\n".join(lines) + "\n"


def render_pot(entries: list[ErrMsg]) -> str:
    parts = [POT_HEAD]
    for entry in entries:
        parts.append(
            f"#. {entry.text}\n"
            f'msgid "{entry.name}"\n'
            'msgstr ""\n\n'
        )
    return "".join(parts)


def unquote(text: str) -> str:
    """还原 .po 引号串里的标准转义。"""
    escapes = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}
    out: list[str] = []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\" and i + 1 < len(text):
            out.append(escapes.get(text[i + 1], text[i + 1]))
            i += 2
        else:
            out.append(char)
            i += 1
    return "".join(out)


def po_quoted(line: str, prefix: str) -> str | None:
    """取「前缀 + 引号串」里的串；格式不符返回 None。"""
    hit = QUOTED_RE.match(line[len(prefix):])
    return unquote(hit.group(1)) if hit else None


class PoState:
    """单份 .po 的解析状态：msgid/msgstr 累积、fuzzy 标记与提交。

    把「逐行分派」与「状态转换」分开：分派层只认行首，状态层只管语义。
    两者混在一个循环里时，每加一种行类型都要再叠一层分支。
    """

    def __init__(self, name: str, problems: list[str]) -> None:
        self.name = name
        self.problems = problems
        self.header: dict[str, str] = {}
        self.entries: dict[str, str] = {}
        self.msgid: str | None = None
        self.msgstr: list[str] = []
        self.target = ""
        self.fuzzy = False

    def mark(self, line: str) -> None:
        if line.startswith("#,") and "fuzzy" in line:
            self.fuzzy = True

    def new_id(self, line: str, lineno: int) -> None:
        self.commit()
        got = po_quoted(line, "msgid ")
        if got is None:
            self.problems.append(f"{self.name}:{lineno} msgid 行不可解析")
            return
        self.msgid = got
        self.target = "id"

    def new_str(self, line: str, lineno: int) -> None:
        got = po_quoted(line, "msgstr ")
        if got is None:
            self.problems.append(f"{self.name}:{lineno} msgstr 行不可解析")
            return
        self.msgstr = [got]
        self.target = "str"

    def more(self, line: str) -> bool:
        """续行；返回 False 表示这行不归任何既存条目。"""
        hit = QUOTED_RE.match(line)
        if not hit or self.msgid is None:
            return False
        if self.target == "str":
            self.msgstr.append(unquote(hit.group(1)))
        else:
            self.msgid += unquote(hit.group(1))
        return True

    def _head(self, value: str) -> None:
        for line in value.splitlines():
            key, sep, rest = line.partition(":")
            if sep:
                self.header[key.strip()] = rest.strip()

    def _store(self, value: str) -> None:
        if self.msgid == "":
            self._head(value)
        elif self.fuzzy:
            self.problems.append(f"{self.name}: msgid 被标记 fuzzy：{self.msgid}")
        elif self.msgid in self.entries:
            self.problems.append(f"{self.name}: msgid 重复：{self.msgid}")
        else:
            self.entries[self.msgid] = value

    def commit(self) -> None:
        if self.msgid is None:
            return
        self._store("".join(self.msgstr))
        self.msgid, self.msgstr, self.fuzzy = None, [], False

    def feed(self, raw: str, lineno: int) -> None:
        line = raw.strip()
        if not line:
            return
        if line.startswith("#"):
            self.mark(line)
            return
        if not self._entry(line, lineno):
            self.problems.append(f"{self.name}:{lineno} 无法识别的行")

    def _entry(self, line: str, lineno: int) -> bool:
        if line.startswith("msgid "):
            self.new_id(line, lineno)
        elif line.startswith("msgstr "):
            self.new_str(line, lineno)
        elif not self.more(line):
            return False
        return True


def parse_po(path: Path, problems: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """解析单行/多行 .po，返回（头部字段, msgid->msgstr）。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(f"{path.name} 不可读取或不是 UTF-8：{exc}")
        return {}, {}

    state = PoState(path.name, problems)
    for lineno, raw in enumerate(text.splitlines(), 1):
        state.feed(raw, lineno)
    state.commit()
    return state.header, state.entries


def check_head(path: Path, header: dict[str, str], problems: list[str]) -> None:
    locale = path.stem
    if header.get("Language") != locale:
        problems.append(f"{path.name}: Language 应为 {locale}")
    charset = header.get("Content-Type", "").lower()
    if "charset=utf-8" not in charset:
        problems.append(f"{path.name}: Content-Type 不是 UTF-8")


def _empty(expected: set[str], entries: dict[str, str]) -> list[str]:
    shared = expected & set(entries)
    return sorted(key for key in shared if not entries[key])


def check_catalog(path: Path, expected: set[str], problems: list[str]) -> None:
    header, entries = parse_po(path, problems)
    check_head(path, header, problems)

    missing = sorted(expected - set(entries))
    if missing:
        problems.append(
            f"{path.name}: 缺少 {len(missing)} 条消息（{', '.join(missing[:4])}…）"
        )
    extra = sorted(set(entries) - expected)
    if extra:
        problems.append(
            f"{path.name}: 多出 {len(extra)} 条消息（{', '.join(extra[:4])}…）"
        )
    empty = _empty(expected, entries)
    if empty:
        problems.append(
            f"{path.name}: {len(empty)} 条未翻译（{', '.join(empty[:4])}…）"
        )


def first_diff(name: str, current: str, expected: str) -> str:
    """给出首个漂移行，便于直接在本地定位。"""
    have = current.splitlines()
    want = expected.splitlines()
    for index, (left, right) in enumerate(zip(have, want), 1):
        if left != right:
            return f"{name}: 第 {index} 行漂移（签入 {left!r}，期望 {right!r}）"
    return f"{name}: 行数漂移（签入 {len(have)}，期望 {len(want)}）"


def write_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def run_gen(root: Path, header: Path, po_dir: Path) -> int:
    entries = parse_header(header)
    write_file(root / "common" / "error_msg_table.c", render_table(entries))
    write_file(po_dir / POT_NAME, render_pot(entries))
    print(f"AIRYMAX-I18N-GEN ok codes={len(entries)}")
    return EXIT_PASS


def _verify(path: Path, rendered: str, problems: list[str]) -> None:
    """比对单份签入产物；读不到或内容漂移都记入问题表。"""
    try:
        current = path.read_text(encoding="utf-8")
    except OSError as exc:
        problems.append(f"{path.name} 不可读取：{exc}")
        return
    if current != rendered:
        problems.append(first_diff(path.name, current, rendered))


def _report(problems: list[str]) -> None:
    """把收集到的问题逐条打到 stderr，一行一条便于外部解析。"""
    for item in problems:
        print(f"error: {item}", file=sys.stderr)


def _rendered(root: Path, po_dir: Path,
              entries: list[ErrMsg]) -> list[tuple[Path, str]]:
    return [
        (root / "common" / "error_msg_table.c", render_table(entries)),
        (po_dir / POT_NAME, render_pot(entries)),
    ]


def _names(entries: list[ErrMsg]) -> set[str]:
    return {entry.name for entry in entries} | {"Unknown error"}


def _checked(catalogs: list[Path], expected: set[str],
             problems: list[str]) -> None:
    for catalog in catalogs:
        check_catalog(catalog, expected, problems)


def run_check(root: Path, header: Path, po_dir: Path) -> int:
    entries = parse_header(header)
    problems: list[str] = []
    for path, rendered in _rendered(root, po_dir, entries):
        _verify(path, rendered, problems)

    catalogs = sorted(po_dir.glob("*.po"))
    if not catalogs:
        problems.append(f"{po_dir} 下没有任何 .po 目录")
    _checked(catalogs, _names(entries), problems)

    if problems:
        _report(problems)
        return EXIT_FAIL

    print(f"AIRYMAX-I18N-CHECK ok codes={len(entries)} locales={len(catalogs)}")
    return EXIT_PASS


def _paths(args: argparse.Namespace) -> tuple[Path, Path, Path]:
    root = (args.root or default_root()).resolve()
    header = (args.header or default_header(root)).resolve()
    po_dir = (args.po_dir or root / "po").resolve()
    return root, header, po_dir


def _mode(args: argparse.Namespace, root: Path, header: Path,
          po_dir: Path) -> int:
    if args.gen:
        return run_gen(root, header, po_dir)
    return run_check(root, header, po_dir)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(add_help=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="比对签入产物（默认）")
    mode.add_argument("--gen", action="store_true", help="重新生成映射表与模板")
    parser.add_argument("--root", type=Path, help="服务子仓根")
    parser.add_argument("--header", type=Path, help="错误码头路径")
    parser.add_argument("--po-dir", type=Path, help="消息目录目录")
    args = parser.parse_args(argv)
    root, header, po_dir = _paths(args)

    try:
        return _mode(args, root, header, po_dir)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
