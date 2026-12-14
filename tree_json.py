#!/usr/bin/env python3
"""读取目录并生成目录树结构的 JSON 数据（支持排除指定后缀/名字/通配符）。"""

from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from pathlib import Path
from typing import Any, Iterable


# ============================================================
# 过滤规则工具
# ============================================================

def normalize_suffixes(suffixes: Iterable[str]) -> set[str]:
    """把用户传入的后缀统一成 '.xxx' 形式，大小写不敏感。'pyc' 与 '.pyc' 等价。"""
    out: set[str] = set()
    for s in suffixes:
        s = (s or '').strip().lower()
        if not s:
            continue
        if not s.startswith('.'):
            s = '.' + s
        out.add(s)
    return out


def matches_suffix(name: str, suffixes: set[str]) -> bool:
    if not suffixes:
        return False
    lower = name.lower()
    return any(lower.endswith(s) for s in suffixes)


def matches_globs(name: str, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return False
    lower = name.lower()
    return any(fnmatch.fnmatchcase(lower, p.lower()) for p in patterns)


# ============================================================
# 主函数
# ============================================================

def build_tree(
    path: str | Path,
    *,
    max_depth: int | None = None,
    include_hidden: bool = False,
    follow_symlinks: bool = False,
    with_size: bool = False,
    with_mtime: bool = False,
    exclude_suffixes: Iterable[str] = (),     # 只对文件生效，如 {'.pyc', 'log'}
    exclude_names: Iterable[str] = (),        # 文件/目录名精确匹配，如 {'__pycache__'}
    exclude_globs: Iterable[str] = (),        # 文件/目录名通配符，如 {'*.min.js', 'test_*'}
    stats: dict[str, int] | None = None,      # 可选，回填 {'seen': N, 'excluded': M}
) -> dict[str, Any]:
    root = Path(path).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"路径不存在: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"不是目录: {root}")

    suffix_set = normalize_suffixes(exclude_suffixes)
    name_set = {n.lower() for n in exclude_names}
    glob_tuple = tuple(exclude_globs)

    if stats is not None:
        stats.setdefault('seen', 0)
        stats.setdefault('excluded', 0)

    visited: set[Path] = set()

    def should_skip(p: Path) -> bool:
        """判断某个目录项是否应被过滤掉。"""
        name = p.name

        # 1. 隐藏项
        if not include_hidden and name.startswith('.'):
            return True

        # 2. 名字精确排除（大小写不敏感）
        if name.lower() in name_set:
            return True

        # 3. glob 模式
        if matches_globs(name, glob_tuple):
            return True

        # 4. 后缀排除：只对文件生效
        if suffix_set:
            try:
                is_link = p.is_symlink()
                if is_link and not follow_symlinks:
                    is_dir = False
                else:
                    is_dir = p.is_dir()
            except OSError:
                is_dir = False
            if not is_dir and matches_suffix(name, suffix_set):
                return True

        return False

    def _node(p: Path, depth: int) -> dict[str, Any]:
        is_link = p.is_symlink()

        if is_link and not follow_symlinks:
            is_dir = False
        else:
            try:
                is_dir = p.is_dir()
            except OSError:
                is_dir = False

        if is_link:
            node_type = 'symlink'
        elif is_dir:
            node_type = 'directory'
        else:
            node_type = 'file'

        node: dict[str, Any] = {'name': p.name, 'type': node_type}

        if with_size or with_mtime:
            try:
                st = p.lstat() if (is_link and not follow_symlinks) else p.stat()
            except OSError:
                st = None
            if st is not None:
                if with_size:
                    node['size'] = st.st_size
                if with_mtime:
                    node['mtime'] = st.st_mtime

        if not is_dir:
            return node

        if follow_symlinks:
            try:
                real = p.resolve()
            except OSError:
                real = p
            if real in visited:
                node['children'] = []
                node['error'] = 'circular symlink'
                return node
            visited.add(real)

        if max_depth is not None and depth >= max_depth:
            node['children'] = []
            node['truncated'] = True
            return node

        try:
            entries = list(p.iterdir())
        except OSError as e:
            node['children'] = []
            node['error'] = f"{type(e).__name__}: {e}"
            return node

        children: list[dict[str, Any]] = []
        for entry in entries:
            if stats is not None:
                stats['seen'] += 1
            if should_skip(entry):
                if stats is not None:
                    stats['excluded'] += 1
                continue
            children.append(_node(entry, depth + 1))

        children.sort(key=lambda n: (n['type'] != 'directory', n['name'].lower()))
        node['children'] = children
        return node

    # 根节点本身不参与排除规则：用户既然指定了这个路径，就是要看它的内容
    return _node(root, 0)


# ============================================================
# 预设排除规则
# ============================================================

PRESETS: dict[str, dict[str, list[str]]] = {
    'python': {
        'suffixes': ['.pyc', '.pyo', '.pyd'],
        'names': ['__pycache__', '.pytest_cache', '.mypy_cache',
                  '.ruff_cache', '.venv', 'venv'],
        'globs': ['*.egg-info'],
    },
    'node': {
        'names': ['node_modules', '.next', '.nuxt', '.turbo',
                  '.cache', 'dist', 'build'],
        'suffixes': ['.log', '.tsbuildinfo'],
    },
    'vcs': {
        'names': ['.git', '.svn', '.hg', '.bzr'],
    },
    'web': {
        'suffixes': ['.map'],
        'names': ['.DS_Store', 'Thumbs.db'],
    },
}


# ============================================================
# CLI
# ============================================================

def _collect(values: list[str] | None) -> list[str]:
    """支持 -x a -x b 和 -x a,b,c 两种写法。"""
    out: list[str] = []
    for v in values or ():
        out.extend(s.strip() for s in v.split(',') if s.strip())
    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description="生成目录树 JSON，支持排除指定后缀/名字/通配符",
    )
    parser.add_argument("path", nargs="?", default=".", help="目录路径（默认当前目录）")
    parser.add_argument("-o", "--output", help="输出到文件（默认打印到 stdout）")
    parser.add_argument("-d", "--max-depth", type=int, default=None, help="最大递归深度")
    parser.add_argument("-a", "--include-hidden", action="store_true", help="包含隐藏文件")
    parser.add_argument("-l", "--follow-symlinks", action="store_true", help="跟随符号链接")
    parser.add_argument("-s", "--with-size", action="store_true", help="包含文件大小")
    parser.add_argument("-t", "--with-mtime", action="store_true", help="包含修改时间")

    parser.add_argument(
        "-x", "--exclude-suffix", action="append", metavar="SUFFIX",
        help="排除的文件后缀，可多次/逗号分隔，例：-x .pyc -x log,tmp（只对文件生效）",
    )
    parser.add_argument(
        "-n", "--exclude-name", action="append", metavar="NAME",
        help="排除的文件/目录名（大小写不敏感），例：-n __pycache__ -n node_modules",
    )
    parser.add_argument(
        "-g", "--exclude-glob", action="append", metavar="PATTERN",
        help="排除的文件/目录名通配符，例：-g '*.min.js' -g 'test_*'",
    )
    parser.add_argument(
        "--preset", action="append", choices=list(PRESETS.keys()),
        help="使用预设排除规则，可叠加：--preset python --preset vcs",
    )
    parser.add_argument("--stats", action="store_true", help="结束时打印过滤统计到 stderr")
    parser.add_argument("--indent", type=int, default=2, help="JSON 缩进空格数（默认 2）")
    args = parser.parse_args()

    suffixes = _collect(args.exclude_suffix)
    names = _collect(args.exclude_name)
    globs = _collect(args.exclude_glob)

    for preset_name in args.preset or ():
        p = PRESETS[preset_name]
        suffixes.extend(p.get('suffixes', []))
        names.extend(p.get('names', []))
        globs.extend(p.get('globs', []))

    stats: dict[str, int] = {}
    try:
        tree = build_tree(
            args.path,
            max_depth=args.max_depth,
            include_hidden=args.include_hidden,
            follow_symlinks=args.follow_symlinks,
            with_size=args.with_size,
            with_mtime=args.with_mtime,
            exclude_suffixes=suffixes,
            exclude_names=names,
            exclude_globs=globs,
            stats=stats if args.stats else None,
        )
    except (FileNotFoundError, NotADirectoryError) as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1

    text = json.dumps(tree, ensure_ascii=False, indent=args.indent)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
        print(f"已写入: {args.output}", file=sys.stderr)
    else:
        print(text)

    if args.stats:
        print(
            f"过滤统计：遍历 {stats.get('seen', 0)} 项, "
            f"排除 {stats.get('excluded', 0)} 项, "
            f"保留 {stats.get('seen', 0) - stats.get('excluded', 0)} 项",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())