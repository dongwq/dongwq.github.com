#!/usr/bin/env python3
"""读取目录并生成目录树结构的 JSON 数据。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def build_tree(
    path: str | Path,
    *,
    max_depth: int | None = None,     # None 表示不限制
    include_hidden: bool = False,    # 是否包含 . 开头的文件/目录
    follow_symlinks: bool = False,   # 是否跟随符号链接
    with_size: bool = False,         # 是否附带文件大小
    with_mtime: bool = False,        # 是否附带修改时间戳
) -> dict[str, Any]:
    root = Path(path).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"路径不存在: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"不是目录: {root}")

    visited: set[Path] = set()  # 仅在跟随符号链接时用于防止成环

    def _node(p: Path, depth: int) -> dict[str, Any]:
        is_link = p.is_symlink()

        # 不跟随链接时，链接一律当作叶子节点，不再展开
        if is_link and not follow_symlinks:
            is_dir = False
        else:
            try:
                is_dir = p.is_dir()
            except OSError:
                is_dir = False

        if is_link:
            node_type = "symlink"
        elif is_dir:
            node_type = "directory"
        else:
            node_type = "file"

        node: dict[str, Any] = {"name": p.name, "type": node_type}

        if with_size or with_mtime:
            try:
                # 不跟随链接时用 lstat 取链接自身的信息
                st = p.lstat() if (is_link and not follow_symlinks) else p.stat()
            except OSError:
                st = None
            if st is not None:
                if with_size:
                    node["size"] = st.st_size
                if with_mtime:
                    node["mtime"] = st.st_mtime

        if not is_dir:
            return node

        # 防止符号链接指向祖先目录造成无限递归
        if follow_symlinks:
            try:
                real = p.resolve()
            except OSError:
                real = p
            if real in visited:
                node["children"] = []
                node["error"] = "circular symlink"
                return node
            visited.add(real)

        # 达到最大深度则不再展开
        if max_depth is not None and depth >= max_depth:
            node["children"] = []
            node["truncated"] = True
            return node

        try:
            entries = list(p.iterdir())
        except OSError as e:  # 权限不足等
            node["children"] = []
            node["error"] = f"{type(e).__name__}: {e}"
            return node

        if not include_hidden:
            entries = [e for e in entries if not e.name.startswith(".")]

        # 排序：目录在前，同类按名称（忽略大小写）
        def sort_key(e: Path):
            try:
                is_d = e.is_dir() and (follow_symlinks or not e.is_symlink())
            except OSError:
                is_d = False
            return (not is_d, e.name.lower())

        entries.sort(key=sort_key)
        node["children"] = [_node(e, depth + 1) for e in entries]
        return node

    return _node(root, 0)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成目录树 JSON")
    parser.add_argument("path", nargs="?", default=".", help="目录路径（默认当前目录）")
    parser.add_argument("-o", "--output", help="输出到文件（默认打印到 stdout）")
    parser.add_argument("-d", "--max-depth", type=int, default=None, help="最大递归深度")
    parser.add_argument("-a", "--include-hidden", action="store_true", help="包含隐藏文件")
    parser.add_argument("-l", "--follow-symlinks", action="store_true", help="跟随符号链接")
    parser.add_argument("-s", "--with-size", action="store_true", help="包含文件大小")
    parser.add_argument("-t", "--with-mtime", action="store_true", help="包含修改时间")
    parser.add_argument("--indent", type=int, default=2, help="JSON 缩进空格数")
    args = parser.parse_args()

    try:
        tree = build_tree(
            args.path,
            max_depth=args.max_depth,
            include_hidden=args.include_hidden,
            follow_symlinks=args.follow_symlinks,
            with_size=args.with_size,
            with_mtime=args.with_mtime,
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())