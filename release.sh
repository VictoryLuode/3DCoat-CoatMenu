#!/usr/bin/env bash
# release.sh — 把「发行 X.Y.Z」变成一次可重复的执行。
#
#   ./release.sh 0.2.1              改版本 → 校验 → 打包 → 提交 → annotated tag → push → gh release → 回读验证
#   ./release.sh 0.2.1 --dry        只演练：显示会改哪些文件，一个字节都不写
#   ./release.sh 0.2.1 --no-push    改 + 打包 + 提交 + tag 后停下，不 push
#
# 跑这个脚本 ＝ 维护者已确认「发行 X.Y.Z」。版本号永远由维护者定；本脚本只把那句话
# 变成机械动作，不必记任何命令。
#
# 配置在 .version-bump.json：声明本仓的版本落点、CHANGELOG、打包命令、产物。
#
# 三条纪律：
#   * 版本号以 coat_side/coatmenu/__init__.py 为准。变更记录和发布标签须一致。
#   * tag 一律 annotated（lightweight 会被 git describe 忽略，实测会退回旧版本）。
#   * gh release create 必须带 --verify-tag，否则 gh 在 tag 不存在时会自己造一个 lightweight tag。
set -euo pipefail
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO"

VERSION=""
DRY=0
PUSH=1
for a in "$@"; do
  case "$a" in
    --dry) DRY=1 ;;
    --no-push) PUSH=0 ;;
    -h|--help) sed -n '3,5p' "$0"; exit 0 ;;
    -*) echo "release: unknown option $a" >&2; exit 2 ;;
    *) VERSION="$a" ;;
  esac
done

die() { printf '\nrelease: %s\n' "$1" >&2; exit 1; }
say() { printf '\n== %s\n' "$1"; }

[ -n "$VERSION" ] || die "usage: ./release.sh <X.Y.Z> [--dry] [--no-push]"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version must look like X.Y.Z"
TAG="v$VERSION"

[ -f .version-bump.json ] || die "no .version-bump.json here — this repo is not wired for release.sh"
PY="$(command -v python || command -v python3 || true)"
[ -n "$PY" ] || die "no python on PATH"
[ -f ./verify.sh ] || die "./verify.sh is missing — releases go through it (see repo-conventions)"

cfg_get() {
  "$PY" -c "import json,sys;print(json.load(open('.version-bump.json',encoding='utf-8')).get(sys.argv[1]) or '')" "$1"
}

# ---------------------------------------------------------------- 1. preflight
say "1. preflight"

if [ "$DRY" -eq 1 ]; then
  echo "   (--dry: skipping the cleanliness / tag-existence checks)"
else
  git rev-parse --git-dir >/dev/null 2>&1 || die "not a git repository"
  dirty="$(git status --porcelain)"
  if [ -n "$dirty" ]; then
    printf '%s\n' "$dirty" | sed 's/^/   /'
    die "working tree is not clean — commit or stash first"
  fi
  branch="$(git rev-parse --abbrev-ref HEAD)"
  [ "$branch" = "main" ] || die "release from main, currently on $branch"
  git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && die "tag $TAG already exists"
  echo "   tree clean, tag $TAG free"
fi

bash ./verify.sh --quick || die "preflight verification failed"
PKG="$(cfg_get package)"
[ "$PKG" = "tools/make_release.py" ] && [ -f "$PKG" ] || die "missing package entry"
ARTIFACTS=()
while IFS= read -r path; do
  ARTIFACTS+=("$path")
done < <("$PY" -c 'import json,sys
for path in json.load(open(".version-bump.json", encoding="utf-8"))["artifacts"]:
    sys.stdout.buffer.write((path.format(version=sys.argv[1]) + "\n").encode("utf-8"))' "$VERSION")
[ "${#ARTIFACTS[@]}" -eq 2 ] || die "expected ZIP and 3dcpack"
[ "${ARTIFACTS[0]}" = "dist/CoatMenu-$TAG.zip" ] || die "unexpected zip"
[ "${ARTIFACTS[1]}" = "dist/CoatMenu-$VERSION.3dcpack" ] || die "unexpected native pack"
printf '   expected artifact: %s\n' "${ARTIFACTS[@]}"

# ---------------------------------------------------------------- 2. 写版本
say "2. apply version $VERSION"

"$PY" - "$VERSION" $([ "$DRY" -eq 1 ] && echo --dry) <<'PYEOF' || die "version write failed"
import datetime, json, pathlib, re, sys
sys.path.insert(0, "tools")
from verify_release import prepare_changelog

ver = sys.argv[1]
dry = "--dry" in sys.argv[1:]
cfg = json.loads(pathlib.Path(".version-bump.json").read_text(encoding="utf-8"))
version_file = pathlib.Path("coat_side/coatmenu/__init__.py")
changelog = pathlib.Path("CHANGELOG.md")
if [(t["kind"], t["path"]) for t in cfg.get("targets", [])] != [("py_version", str(version_file.as_posix()))]:
    sys.exit("Unexpected release target")
if cfg.get("changelog") != changelog.name:
    sys.exit("Unexpected changelog location")
current = version_file.read_bytes().decode("utf-8")
updated, count = re.subn(r'^__version__\s*=\s*"[^"]+"', f'__version__ = "{ver}"', current, flags=re.M)
if count != 1:
    sys.exit("Expected one literal __version__")
notes = prepare_changelog(changelog.read_bytes().decode("utf-8"), ver, datetime.date.today())
for file, contents in [(version_file, updated), (changelog, notes)]:
    if dry:
        print(f"   would update {file}")
    else:
        file.write_bytes(contents.encode("utf-8"))
        print(f"   updated {file}")
PYEOF

if [ "$DRY" -eq 1 ]; then
  say "dry run"
  echo "   nothing was written. Re-run without --dry to release $TAG."
  exit 0
fi

# ---------------------------------------------------------------- 3. 改完再验
say "3. verify after the bump"
bash ./verify.sh || die "post-bump verification failed"

say "4. build and verify both packages"
"$PY" "$PKG" "$VERSION" || die "packaging failed"
"$PY" tools/verify_release.py "$VERSION" || die "package read-back failed"
for artifact in "${ARTIFACTS[@]}"; do
  [ -s "$artifact" ] || die "missing release file: $artifact"
done

say "5. commit only the version and changelog, then tag"
FILES=(coat_side/coatmenu/__init__.py CHANGELOG.md)
git add -- "${FILES[@]}"
if git diff --cached --quiet -- "${FILES[@]}"; then
  echo "   version $VERSION is already committed, tagging HEAD"
else
  git commit --only -q -m "chore(release): $VERSION" -- "${FILES[@]}" || die "commit failed"
fi
git tag -a "$TAG" -m "$TAG" || die "tag creation failed"
[ "$(git cat-file -t "$TAG")" = "tag" ] || die "expected an annotated tag"
[ "$(git rev-parse "$TAG^{commit}")" = "$(git rev-parse HEAD)" ] || die "tag target mismatch"

# ---------------------------------------------------------------- 6. push
if [ "$PUSH" -eq 1 ]; then
  say "6. push"
  git push origin HEAD || die "push failed"
  git push origin "$TAG" || die "tag push failed"
else
  say "6. push  (skipped: --no-push)"
fi

# ---------------------------------------------------------------- 7. release notes + gh release
NOTES="$(mktemp)"
trap 'rm -f "$NOTES"' EXIT
NOTES_ARG="$(cygpath -m "$NOTES" 2>/dev/null || printf '%s' "$NOTES")"
"$PY" - "$VERSION" "$NOTES_ARG" <<'PYEOF'
import pathlib, sys
sys.path.insert(0, "tools")
from verify_release import release_notes

text = pathlib.Path("CHANGELOG.md").read_text(encoding="utf-8")
pathlib.Path(sys.argv[2]).write_text(release_notes(text, sys.argv[1]), encoding="utf-8")
PYEOF

if [ "$PUSH" -eq 1 ]; then
  say "7. github release"
  gh release create "$TAG" "${ARTIFACTS[@]}" \
      --verify-tag \
      --title "$(cfg_get title_prefix) $VERSION" \
      --notes-file "$NOTES_ARG" || die "gh release create failed (tag is pushed; create the release by hand)"
else
  say "7. github release  (skipped: --no-push)"
fi
say "8. read back"
if [ "$PUSH" -eq 1 ]; then
  "$PY" tools/verify_release.py "$VERSION" --published || die "published release verification failed"
  printf '\nreleased %s\n' "$TAG"
else
  "$PY" tools/verify_release.py "$VERSION"
  printf '\nlocal only: %s\n' "$TAG"
fi
