#!/usr/bin/env bash
# Standalone launcher for trusted archives from deploy/package_release.py.
set -euo pipefail
umask 077

if (( $# == 0 )); then
    shopt -s nullglob
    packages=(./xtyf-manager-*.tar.gz)
    if (( ${#packages[@]} != 1 )); then
        echo "请指定唯一的更新包路径，例如 bash update.sh ./xxx.tar.gz" >&2
        exit 2
    fi
    set -- "${packages[0]}"
fi
archive=$1
shift
if [[ ! -f "$archive" || ! -r "$archive" ]]; then
    echo "无法读取更新包 $archive" >&2
    exit 2
fi
archive=$(realpath -e -- "$archive")
if [[ -f "$archive.sha256" ]]; then
    # The archive may have been renamed. Never follow paths from the sidecar.
    expected=$(awk 'NR == 1 {print $1}' "$archive.sha256")
    actual=$(sha256sum < "$archive")
    if [[ ! $expected =~ ^[a-fA-F0-9]{64}$ || ${expected,,} != "${actual%% *}" ]]; then
        echo "SHA256 校验失败 $archive" >&2
        exit 1
    fi
fi
work=$(mktemp -d /tmp/xtyf-update.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
python3 - "$archive" "$work" <<'PY'
from pathlib import Path
import shutil
import sys
import tarfile

target = Path(sys.argv[2])
with tarfile.open(sys.argv[1], "r:gz") as package:
    for member in package:
        path = Path(member.name)
        if not member.isfile() or path.is_absolute() or ".." in path.parts or len(path.parts) < 2:
            raise SystemExit(f"非法更新包条目 {member.name}")
        dest = target / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with package.extractfile(member) as src, dest.open("xb") as out:
            shutil.copyfileobj(src, out)
PY
roots=("$work"/*)
if (( ${#roots[@]} != 1 )) || [[ ! -f "${roots[0]}/release-manifest.json" || ! -f "${roots[0]}/deploy/update_release.py" ]]; then
    echo "更新包目录结构错误" >&2
    exit 1
fi
cd "${roots[0]}"
if (( EUID == 0 )); then
    python3 deploy/update_release.py "$@"
else
    sudo python3 deploy/update_release.py "$@"
fi
