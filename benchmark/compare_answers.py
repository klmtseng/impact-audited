#!/usr/bin/env python3
"""Compare `gitnexus impact` answers with direct callers found by syntax tree.

`scan_contamination.py` relies on the indexer's own "dropped file" log lines, so
it cannot tell a fixed version from one that merely stopped logging. This script
checks the answers themselves, and works on any GitNexus version.

Ground truth: calls to a uniquely defined top-level symbol, made through a name
the calling file imports or defines, or as an attribute of an imported name. A
caller counts as reported if its file appears at any depth of the answer, so
this measures omissions only, not over-reporting.

Usage (index the repo with GitNexus first):
  python compare_answers.py <repo_path> <src_subdir> --graph-repo <index name>
"""
import argparse
import ast
import collections
import json
import subprocess
import tempfile
from pathlib import Path


def direct_callers(root, src):
    """Return ({symbol: defining files}, {symbol: files that call it})."""
    trees = {
        path.relative_to(root).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(Path(root, src).rglob("*.py"))
    }
    top_level = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    defs, calls = collections.defaultdict(set), collections.defaultdict(set)
    for name, tree in trees.items():
        for node in tree.body:
            if (isinstance(node, top_level) and len(node.name) >= 4
                    and not node.name.startswith("__")):
                defs[node.name].add(name)
    for name, tree in trees.items():
        original = {n.name: n.name for n in tree.body if isinstance(n, top_level)}
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    original[alias.asname or alias.name] = alias.name
                    imported.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                imported |= {(a.asname or a.name).split(".")[0] for a in node.names}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and original.get(func.id) in defs:
                calls[original[func.id]].add(name)
            elif (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                    and func.value.id in imported and func.attr in defs):
                calls[func.attr].add(name)
    return defs, calls


def parse_answer(stdout):
    """Return the impact JSON object, skipping banner and log lines."""
    decoder, offset = json.JSONDecoder(), 0
    for line in stdout.splitlines(keepends=True):
        if line.startswith("{"):
            try:
                data, _ = decoder.raw_decode(stdout[offset:])
            except ValueError:
                data = {}
            if any(key in data for key in ("target", "error", "status")):
                return data
        offset += len(line)
    raise SystemExit(f"error: no impact answer in output: {stdout[-300:]!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo")
    parser.add_argument("src")
    parser.add_argument("--graph-repo", required=True)
    parser.add_argument("--gitnexus", default="gitnexus")
    args = parser.parse_args()

    usage = subprocess.run([args.gitnexus, "impact", "--help"], capture_output=True,
                           text=True, check=True).stdout
    defs, calls = direct_callers(args.repo, args.src)
    symbols = [s for s in sorted(defs) if calls[s] and len(defs[s]) == 1]
    if not symbols:
        raise SystemExit("error: no symbols to compare")
    errors, omissions = [], {}
    for symbol in symbols:
        command = [args.gitnexus, "impact", symbol, "-r", args.graph_repo, "--include-tests"]
        if "--limit" in usage:
            command += ["-f", next(iter(defs[symbol])), "--limit", "100000"]
        # A file, not a pipe: GitNexus 1.6.12 can cut piped output at 64 KiB and exit 0.
        with tempfile.TemporaryFile("w+", encoding="utf-8") as output:
            subprocess.run(command, stdout=output, stderr=subprocess.DEVNULL, check=False)
            output.seek(0)
            answer = parse_answer(output.read())
        if answer.get("error") or answer.get("status") not in (None, "ok", "success"):
            errors.append(symbol)
            continue
        reported = {entry["filePath"] for level in answer.get("byDepth", {}).values()
                    for entry in level}
        missing = calls[symbol] - defs[symbol] - reported
        if missing:
            omissions[symbol] = sorted(missing)
    print(f"symbols compared: {len(symbols)}")
    print(f"explicit errors: {len(errors)} {errors}")
    print(f"answers omitting a caller in another file: {len(omissions)}")
    for symbol, files in omissions.items():
        print(f"  {symbol}: {', '.join(files)}")


if __name__ == "__main__":
    main()
