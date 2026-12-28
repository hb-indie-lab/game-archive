#!/usr/bin/env python3
"""사이트 게임 목록 JSON을 검사한다 (ADR-003: 목록 JSON 실수가 사이트 전체를 깨뜨림).

검사 항목
- JSON 문법
- 배열 또는 {"games": [...]} 형태
- 항목마다 id·title 존재, id 형식, id 중복 없음
- 항목마다 games/<id>/index.html 존재

환경변수: GAMES_JSON (기본 site/games.json), GAMES_DIR (기본 games)
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

GAMES_JSON = Path(os.environ.get("GAMES_JSON", "site/games.json"))
GAMES_DIR = Path(os.environ.get("GAMES_DIR", "games"))
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
REQUIRED = ("id", "title")


def main() -> int:
    if not GAMES_JSON.exists():
        print(f"FAIL {GAMES_JSON} 없음", file=sys.stderr)
        return 1
    try:
        data = json.loads(GAMES_JSON.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"FAIL {GAMES_JSON} JSON 문법 오류: {e.lineno}행 {e.colno}열 — {e.msg}", file=sys.stderr)
        return 1

    games = data if isinstance(data, list) else data.get("games") if isinstance(data, dict) else None
    if not isinstance(games, list):
        print("FAIL 목록은 배열이거나 games 배열을 가진 객체여야 함", file=sys.stderr)
        return 1

    errors, seen = [], set()
    for i, g in enumerate(games):
        where = f"{i}번째 항목"
        if not isinstance(g, dict):
            errors.append(f"{where}: 객체가 아님")
            continue
        for k in REQUIRED:
            if not str(g.get(k, "")).strip():
                errors.append(f"{where}: {k} 없음")
        gid = str(g.get("id", ""))
        if gid and not ID_RE.match(gid):
            errors.append(f"{where}: id 형식 오류 {gid!r}")
        if gid in seen:
            errors.append(f"{where}: id 중복 {gid!r}")
        seen.add(gid)
        if gid and not (GAMES_DIR / gid / "index.html").exists():
            errors.append(f"{where}: {GAMES_DIR}/{gid}/index.html 없음")

    for e in errors:
        print(f"FAIL {e}", file=sys.stderr)
    if errors:
        return 1
    print(f"OK  게임 {len(games)}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())
