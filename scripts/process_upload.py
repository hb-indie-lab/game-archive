#!/usr/bin/env python3
"""uploads/ 의 게임 zip을 검증하고 games/<id>/ 로 풀어 목록 JSON에 등록한다.

ADR-005 1단계. 업로드된 코드는 실행하지 않고 파일로만 다룬다 (표준 라이브러리만 사용).

환경변수 (기본값은 ADR-002 구조 기준)
  UPLOADS_DIR   업로드 zip 폴더               (기본 uploads)
  GAMES_DIR     게임 폴더                     (기본 games)
  GAMES_JSON    사이트 게임 목록 JSON          (기본 site/games.json)
  MAX_FILE_MB   파일 하나 최대 크기 (압축 해제 후, MB)  (기본 10)
  MAX_TOTAL_MB  게임 하나 전체 최대 크기 (압축 해제 후, MB) (기본 20)
  MAX_FILES     게임 하나 최대 파일 수         (기본 100)

종료 코드: 0 = 성공(처리할 zip 없음 포함), 1 = 검증 실패
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
import unicodedata
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

UPLOADS_DIR = Path(os.environ.get("UPLOADS_DIR", "uploads"))
GAMES_DIR = Path(os.environ.get("GAMES_DIR", "games"))
GAMES_JSON = Path(os.environ.get("GAMES_JSON", "site/games.json"))
MB = 1024 * 1024
MAX_FILE = int(os.environ.get("MAX_FILE_MB", "10")) * MB
MAX_TOTAL = int(os.environ.get("MAX_TOTAL_MB", "20")) * MB
MAX_FILES = int(os.environ.get("MAX_FILES", "100"))

ALLOWED_EXT = {
    ".html", ".htm", ".js", ".mjs", ".css", ".json", ".txt", ".md",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
    ".mp3", ".ogg", ".wav", ".m4a",
    ".woff", ".woff2", ".ttf", ".otf",
    ".wasm", ".glb", ".gltf", ".bin",
}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")

# meta.json 필드: (필수 여부, 최대 글자 수, 참가자에게 보여줄 이름)
META_FIELDS = {
    "title": (True, 40, "게임 제목(title)"),
    "description": (True, 100, "한 줄 소개(description)"),
    "maker": (True, 40, "만든 사람(maker)"),
    "duration": (True, 20, "제작 기간(duration)"),
}
# 스타터 키트 template/meta.json의 기본값: (그 값, 보여줄 이름). 그대로 내면 거절
TEMPLATE_VALUES = {
    "id": ("my-game", "id"),
    "title": ("내 게임 제목", "title"),
    "description": ("한 줄 소개", "description"),
    "maker": ("이름 또는 닉네임", "maker"),
}
# 이모지 조합에 쓰이는 글자는 허용 (ZWJ). 나머지 제어·서식 문자는 막는다
ALLOWED_FORMAT_CHARS = {"\u200d"}
KST = timezone(timedelta(hours=9))


class UploadError(Exception):
    """검증 실패. reason = 무엇이 문제인지, fix = 참가자가 어떻게 고치면 되는지."""

    def __init__(self, reason: str, fix: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.fix = fix


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    return re.sub(r"-{2,}", "-", s)[:40]


def safe_member_path(name: str) -> PurePosixPath:
    """zip 안 경로가 안전한지 확인한다 (경로 조작·절대 경로 차단)."""
    bad = "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name)
    p = PurePosixPath(name)
    if bad or any(part in ("..", "") for part in p.parts):
        raise UploadError(
            f"허용되지 않는 파일 경로가 있어요: {name}",
            "게임 폴더 안의 파일들을 선택해서 압축 프로그램 기본 기능으로 다시 압축해 주세요.",
        )
    return p


def is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def strip(p: PurePosixPath, prefix: PurePosixPath | None) -> PurePosixPath:
    return PurePosixPath(*p.parts[1:]) if prefix is not None else p


def inspect_zip(zf: zipfile.ZipFile):
    """압축을 풀기 전에 목록만 보고 검증한다. (파일 목록, 최상위 폴더 접두어) 반환."""
    files: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
    total = 0
    for info in zf.infolist():
        p = safe_member_path(info.filename)
        if info.is_dir():
            continue
        if is_symlink(info):
            raise UploadError(
                f"바로가기(심볼릭 링크) 파일이 들어 있어요: {info.filename}",
                "바로가기 대신 실제 파일을 넣어서 다시 압축해 주세요.",
            )
        if p.parts[0] == "__MACOSX" or p.name in (".DS_Store", "Thumbs.db", "desktop.ini"):
            continue  # 운영체제가 만든 부산물은 건너뜀
        if info.file_size > MAX_FILE:
            raise UploadError(
                f"파일 하나가 너무 커요 ({info.file_size // MB}MB, 최대 {MAX_FILE // MB}MB): {info.filename}",
                "이미지나 소리 파일을 줄이거나 압축률이 높은 형식(webp, ogg 등)으로 바꿔 주세요.",
            )
        total += info.file_size
        files.append((info, p))

    if not files:
        raise UploadError("zip 안에 파일이 없어요", "게임 파일을 넣어서 다시 압축해 주세요.")
    if len(files) > MAX_FILES:
        raise UploadError(
            f"파일이 너무 많아요 ({len(files)}개, 최대 {MAX_FILES}개)",
            "게임에 쓰지 않는 파일(백업, 원본 이미지 등)을 빼고 다시 압축해 주세요.",
        )
    if total > MAX_TOTAL:
        raise UploadError(
            f"게임 전체 크기가 너무 커요 ({total // MB}MB, 최대 {MAX_TOTAL // MB}MB)",
            "쓰지 않는 파일을 빼거나 이미지·소리 파일 크기를 줄여 주세요.",
        )

    # 폴더째 압축한 경우(최상위 폴더 하나) 그 폴더를 벗겨 낸다
    tops = {p.parts[0] for _, p in files}
    prefix = None
    if len(tops) == 1 and all(len(p.parts) > 1 for _, p in files):
        prefix = PurePosixPath(next(iter(tops)))

    rel_names = {strip(p, prefix).as_posix() for _, p in files}
    if "index.html" not in rel_names:
        raise UploadError(
            "zip 맨 위에 index.html이 없어요",
            "시작 파일 이름을 index.html로 하고, 게임 폴더 안의 파일들을 선택해서 압축해 주세요.",
        )
    if "meta.json" not in rel_names:
        raise UploadError(
            "zip 맨 위에 meta.json이 없어요",
            "템플릿에 있는 meta.json을 게임 폴더에 넣고 내용을 채워서 같이 압축해 주세요.",
        )

    for _, p in files:
        rel = strip(p, prefix)
        if rel.as_posix() == "meta.json":
            continue
        if rel.suffix.lower() not in ALLOWED_EXT:
            raise UploadError(
                f"올릴 수 없는 파일 종류예요: {rel.as_posix()}",
                "게임에 필요 없는 파일이면 빼 주세요. 필요한 파일이면 운영진에게 알려 주세요.",
            )
    return files, prefix


def check_text(field: str, value, max_len: int, label: str) -> str:
    if not isinstance(value, str):
        raise UploadError(
            f"meta.json의 {label} 값이 글자가 아니에요",
            f'값을 큰따옴표로 감싸 주세요. 예: "{field}": "..."',
        )
    value = value.strip()
    if not value:
        raise UploadError(f"meta.json의 {label}이 비어 있어요", "따옴표 안에 내용을 적어 주세요.")
    for ch in value:
        if unicodedata.category(ch).startswith("C") and ch not in ALLOWED_FORMAT_CHARS:
            raise UploadError(
                f"meta.json의 {label}에 줄바꿈이나 보이지 않는 특수 문자가 들어 있어요",
                "한 줄로, 일반 글자만 써 주세요.",
            )
    if len(value) > max_len:
        raise UploadError(
            f"meta.json의 {label}이 너무 길어요 ({len(value)}자, 최대 {max_len}자)",
            f"{max_len}자 이내로 줄여 주세요.",
        )
    return value


def read_meta(zf: zipfile.ZipFile, files, prefix) -> dict:
    info = next(i for i, p in files if strip(p, prefix).as_posix() == "meta.json")
    if info.file_size > 64 * 1024:
        raise UploadError("meta.json 파일이 너무 커요", "템플릿의 meta.json 항목만 남겨 주세요.")
    try:
        raw = zf.read(info).decode("utf-8-sig")  # 메모장이 붙이는 BOM 허용
        meta = json.loads(raw)
    except UnicodeDecodeError as e:
        raise UploadError(
            "meta.json을 글자로 읽을 수 없어요 (인코딩 문제)",
            "메모장에서 저장할 때 인코딩을 UTF-8로 골라 주세요.",
        ) from e
    except json.JSONDecodeError as e:
        raise UploadError(
            f"meta.json 형식이 틀렸어요 ({e.lineno}번째 줄 근처)",
            "따옴표·쉼표·중괄호가 템플릿과 같은지 확인해 주세요. 마지막 항목 뒤에는 쉼표가 없어야 해요.",
        ) from e
    if not isinstance(meta, dict):
        raise UploadError("meta.json이 { } 로 시작하고 끝나야 해요", "템플릿의 meta.json을 그대로 고쳐서 써 주세요.")

    clean = {}
    for field, (required, max_len, label) in META_FIELDS.items():
        if field not in meta:
            if required:
                raise UploadError(f"meta.json에 {label} 항목이 없어요", "템플릿의 meta.json에 있는 항목을 지우지 말아 주세요.")
            continue
        clean[field] = check_text(field, meta[field], max_len, label)

    if "id" in meta and meta["id"] not in (None, ""):
        if not isinstance(meta["id"], str):
            raise UploadError("meta.json의 id 값이 글자가 아니에요", '예: "id": "school-run"')
        clean["id"] = meta["id"].strip()

    # 스타터 키트 템플릿 값을 그대로 둔 경우
    left = [label for field, label in TEMPLATE_VALUES.items() if clean.get(field) == label[0]]
    if left:
        raise UploadError(
            f"meta.json에 템플릿 기본값이 그대로 있어요: {', '.join(l[1] for l in left)}",
            "우리 게임에 맞게 내용을 바꿔 주세요.",
        )
    return clean


def load_list(path: Path):
    """목록 JSON을 읽는다. 배열 또는 {"games": [...]} 형태 모두 지원."""
    if not path.exists():
        return [], None
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data, None
    if isinstance(data, dict) and isinstance(data.get("games"), list):
        return data["games"], data
    raise UploadError(f"{path} 형식을 알 수 없어요 (운영진 확인 필요)", "")


def save_list(path: Path, games: list, wrapper):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = games if wrapper is None else {**wrapper, "games": games}
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def extract(zf: zipfile.ZipFile, files, prefix, dest: Path) -> None:
    dest.mkdir(parents=True)
    dest_resolved = dest.resolve()
    for info, p in files:
        rel = strip(p, prefix)
        if rel.as_posix() == "meta.json":
            continue
        target = (dest / rel.as_posix()).resolve()
        if dest_resolved not in target.parents:
            raise UploadError(f"허용되지 않는 파일 경로가 있어요: {p.as_posix()}", "다시 압축해 주세요.")
        target.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        with zf.open(info) as src, open(target, "wb") as out:
            while chunk := src.read(64 * 1024):
                written += len(chunk)
                if written > MAX_FILE:  # 헤더 크기를 속인 zip 대비
                    raise UploadError(f"파일 하나가 너무 커요: {p.as_posix()}", "파일 크기를 줄여 주세요.")
                out.write(chunk)


def process(zip_path: Path) -> str:
    with zipfile.ZipFile(zip_path) as zf:
        files, prefix = inspect_zip(zf)
        meta = read_meta(zf, files, prefix)

        game_id = meta.get("id") or slugify(zip_path.stem)
        if not ID_RE.match(game_id):
            raise UploadError(
                f"게임 주소(id)로 쓸 수 없는 이름이에요: {game_id!r}",
                'meta.json에 "id"를 영어 소문자·숫자·하이픈(-)으로 2~40자 적어 주세요. 예: "school-run"',
            )

        dest = GAMES_DIR / game_id
        games, wrapper = load_list(GAMES_JSON)
        if dest.exists() or any(isinstance(g, dict) and g.get("id") == game_id for g in games):
            raise UploadError(
                f"이미 다른 게임이 쓰고 있는 주소(id)예요: {game_id}",
                'meta.json의 "id"를 다른 이름으로 바꿔 주세요. 예: 뒤에 조 이름 붙이기',
            )

        # 검증을 모두 통과한 뒤에만 쓴다. 쓰는 도중 실패하면 만든 폴더를 지운다
        try:
            extract(zf, files, prefix, dest)
        except Exception:
            shutil.rmtree(dest, ignore_errors=True)
            raise

    entry = {
        "id": game_id,
        "title": meta["title"],
        "description": meta["description"],
        "maker": meta["maker"],
        "duration": meta["duration"],
        "uploaded": datetime.now(KST).strftime("%Y-%m-%d"),
    }
    games.append(entry)
    save_list(GAMES_JSON, games, wrapper)
    zip_path.unlink()
    return game_id


def md_cell(text: str) -> str:
    """요약 표 칸에 넣을 글자 (표가 깨지지 않게)."""
    return text.replace("|", "\\|").replace("\n", " ")


def write_summary(done: list[tuple[str, str]], failed: list[tuple[str, UploadError]]) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    with open(summary, "a", encoding="utf-8") as f:
        f.write("## 게임 업로드 검사 결과\n\n")
        if done:
            f.write("### 통과\n\n| zip | 게임 주소(id) |\n| --- | --- |\n")
            for name, gid in done:
                f.write(f"| `{md_cell(name)}` | `{gid}` |\n")
            f.write("\n다음 단계: PR의 게임 미리보기 주소에서 직접 실행해 보고 Squash and merge (ADR-003·005)\n\n")
        if failed:
            f.write("### 통과 못 함\n\n아래 **참가자에게 전할 말**을 그대로 보내면 돼요.\n\n")
            f.write("| zip | 문제 | 참가자에게 전할 말 |\n| --- | --- | --- |\n")
            for name, err in failed:
                f.write(f"| `{md_cell(name)}` | {md_cell(err.reason)} | {md_cell(err.fix or '운영진이 확인할게요.')} |\n")
            f.write("\n통과 못 한 zip은 `uploads/`에 그대로 남아 있어요. 고친 zip을 받으면 이 PR은 닫고 새로 올려 주세요.\n")


def main() -> int:
    zips = sorted(UPLOADS_DIR.glob("*.zip")) if UPLOADS_DIR.exists() else []
    if not zips:
        print("처리할 zip 없음")
        return 0

    done: list[tuple[str, str]] = []
    failed: list[tuple[str, UploadError]] = []
    for z in zips:
        try:
            gid = process(z)
            done.append((z.name, gid))
            print(f"OK   {z.name} -> {GAMES_DIR}/{gid}/")
        except zipfile.BadZipFile:
            err = UploadError("zip 파일이 아니거나 깨져 있어요", "압축을 다시 해서 보내 주세요.")
            failed.append((z.name, err))
            print(f"FAIL {z.name}: {err.reason}", file=sys.stderr)
        except UploadError as err:
            failed.append((z.name, err))
            print(f"FAIL {z.name}: {err.reason} / 고치는 법: {err.fix}", file=sys.stderr)

    write_summary(done, failed)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"ids={' '.join(gid for _, gid in done)}\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
