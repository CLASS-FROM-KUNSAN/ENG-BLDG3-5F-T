"""모든 스크립트·워크플로가 쓰는 '올릴 저장소' — config 의 [github] owner/repo 하나만 봅니다.

사용자 결정: config.example.toml 에 지정된 저장소 기준으로 모든 스크립트가 작동해야 합니다.
저장소 이름을 스크립트·워크플로에 적지 않고, 워크플로가 돌고 있는 저장소(github.repository)
에 기대지도 않습니다 — 코드 저장소와 올릴 저장소가 다를 수 있기 때문입니다
(config.example.toml: '소스코드 저장소와 달라도 됩니다').

읽는 순서: config.toml(있으면, PC) → config.example.toml(GitHub Actions 등 config.toml 이 없는 곳).

    python -m syncnote.repo_target              owner/repo
    python -m syncnote.repo_target --url        https://github.com/owner/repo
    python -m syncnote.repo_target --url actions https://github.com/owner/repo/actions
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(path: Path) -> dict:
    try:
        import tomllib  # type: ignore[import-not-found]
    except ModuleNotFoundError:          # 3.10
        import tomli as tomllib  # type: ignore[no-redef]
    with path.open("rb") as fh:
        return tomllib.load(fh)


def config_file(root: Path = ROOT) -> Path:
    import os

    env = os.environ.get("SYNCNOTE_CONFIG")
    for p in ([Path(env)] if env else []) + [root / "config.toml", root / "config.example.toml"]:
        if p.is_file():
            return p
    raise FileNotFoundError("config.toml 도 config.example.toml 도 없습니다")


def slug(root: Path = ROOT) -> str:
    """'owner/repo'. 둘 중 하나라도 비어 있으면 ValueError — 엉뚱한 곳으로 가지 않게."""
    path = config_file(root)
    gh = (_read(path).get("github") or {})
    owner, repo = str(gh.get("owner") or "").strip(), str(gh.get("repo") or "").strip()
    if not owner or not repo:
        raise ValueError(f"{path.name} 의 [github] owner/repo 가 비어 있습니다")
    return f"{owner}/{repo}"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        s = slug()
    except (OSError, ValueError) as exc:
        print(f"저장소를 정하지 못했습니다: {exc}", file=sys.stderr)
        return 2
    if args[:1] == ["--url"]:
        tail = "/".join(args[1:])
        print(f"https://github.com/{s}" + (f"/{tail}" if tail else ""))
    else:
        print(s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
