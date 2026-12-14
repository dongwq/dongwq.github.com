下面在 Python 脚本的基础上加了一组排除参数，**后缀只对文件生效**（目录不受 `-x` 影响，避免误杀 `foo.tar.gz/` 这种目录），同时补了常用的名字排除和 glob 排除。

## 一、完整代码 `tree_json.py`

```python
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
```

## 二、使用示例

```bash
# 只排除 .pyc 和 .log（后缀可写 .pyc 或 pyc）
python tree_json.py . -x .pyc -x log

# 逗号分隔写法
python tree_json.py . -x pyc,log,tmp,swp -o tree.json

# 用预设：排除 Python + 版本控制目录，包含隐藏文件
python tree_json.py /data/project --preset python --preset vcs -a -s -o tree.json

# 名字排除 + 通配符排除
python tree_json.py . -n __pycache__ -n node_modules -g '*.min.js' -g 'test_*'

# 带统计
python tree_json.py . -x pyc --stats -o tree.json
# 输出到 stderr：过滤统计：遍历 1523 项, 排除 87 项, 保留 1436 项
```

## 三、代码中调用

```python
from tree_json import build_tree

tree = build_tree(
    '/data/project',
    include_hidden=False,
    with_size=True,
    exclude_suffixes=['.pyc', '.log'],
    exclude_names=['__pycache__', 'node_modules', '.git'],
    exclude_globs=['*.min.js', 'test_*'],
)
```

## 四、几个关键设计

### 1. 后缀只对文件生效

`exclude_suffixes` 只在 `not is_dir` 时参与判断。这样：

| 情况 | 是否被排除 |
|---|---|
| `main.pyc`（文件） | ✅ |
| `archive.tar.gz`（文件） | 传 `.gz` 或 `.tar.gz` 都 ✅ |
| `foo.tar.gz/`（**目录**） | ❌ 不误杀 |
| `node_modules/`（目录） | 用 `-n node_modules` 排除 |

如果你希望目录名也按"后缀"处理（比如 `*.egg-info`），用 `-g '*.egg-info'` 更准确。

### 2. 后缀书写宽容

- `pyc`、`.pyc`、`PYC` 等价，统一规范成 `.pyc`
- 大小写不敏感：`Main.PYC` 也会被 `-x pyc` 排除
- 多段后缀可精确匹配：`-x .tar.gz` 只匹配 `xxx.tar.gz`，不会匹配 `xxx.gz`

### 3. 名字/glob 也做大小写不敏感

`-n README.md` 会排除 `readme.md`、`README.MD`。这在 Linux 上理论上会误杀同名不同大小写的文件，但实际场景极少，换来的是更好的跨平台一致性。

### 4. 根节点永远保留

如果用户传 `path=./node_modules` 同时 `-n node_modules`，根**仍然展开**——因为用户明确指定了要看这个目录的内容。排除规则只对子项生效。

### 5. 过滤在递归之前发生

`should_skip` 判断发生在进入 `_node` 之前，被排除的目录整棵子树都不会遍历。这对 `node_modules`、`__pycache__` 这种大目录能明显加速。

### 6. 三个预设有叠加能力

`--preset` 可重复，等于把几组规则合并。不用预设时行为与上一版完全兼容（不传 `-x/-n/-g` 就不过滤任何东西）。

### 7. 保留所有旧参数

`-d`、`-a`、`-l`、`-s`、`-t` 语义不变；`--stats` 是唯一新增的输出，且只写 `stderr`，不污染 JSON 内容。