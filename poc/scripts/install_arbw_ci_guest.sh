#!/usr/bin/env bash
# ARBWのCI専用Lima VM内で実行する。n8n・arbw-poc・ホスト側の設定は変更しない。
set -euo pipefail
RUNNER_USER=arbwci
RUNNER_HOME=/home/arbwci
RUNNER_DIR="$RUNNER_HOME/actions-runner"
REPO_URL=https://github.com/TomomasaSekino/ARBW
RUNNER_NAME=luna-arbw-ci

prepare() {
  test "$(uname -s)" = Linux && test "$(uname -m)" = x86_64 || {
    echo "Linux x86_64 VM以外では実行しません" >&2; exit 1;
  }
  if findmnt -rn -t 9p,virtiofs,fuse.sshfs | grep -q .; then
    echo "ホスト共有が存在します。CI VMへの登録を拒否しました" >&2; exit 1
  fi

  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    ca-certificates curl git jq tar python3 docker.io php-cli
  sudo systemctl enable --now docker
  sudo systemctl is-active --quiet docker

  if ! id "$RUNNER_USER" >/dev/null 2>&1; then
    sudo useradd --create-home --shell /bin/bash "$RUNNER_USER"
  fi
  if id -nG "$RUNNER_USER" | tr ' ' '\n' | grep -Eq '^(sudo|adm)$'; then
    echo "runner用ユーザーに禁止グループがあります" >&2; exit 1
  fi
  # GitHub Actionsのservices.postgresにはDockerが必要。
  # dockerグループはVM内の管理者相当なので、ホスト共有のない専用VMに限定する。
  sudo usermod -aG docker "$RUNNER_USER"
  sudo -u "$RUNNER_USER" docker info >/dev/null
  sudo install -d -o "$RUNNER_USER" -g "$RUNNER_USER" -m 0700 "$RUNNER_DIR"

  sudo -u "$RUNNER_USER" env RUNNER_DIR="$RUNNER_DIR" python3 - <<'PY'
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tarfile
import tempfile
import urllib.request

root = Path(os.environ["RUNNER_DIR"])
if (root / "config.sh").is_file():
    print("ARBW_CI_RUNNER_PACKAGE_ALREADY_INSTALLED")
else:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ARBW-CI-installer"}
    request = urllib.request.Request(
        "https://api.github.com/repos/actions/runner/releases/latest", headers=headers
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        release = json.load(response)
    assets = [
        item for item in release["assets"]
        if item["name"].startswith("actions-runner-linux-x64-")
        and item["name"].endswith(".tar.gz")
    ]
    if len(assets) != 1 or not assets[0].get("digest", "").startswith("sha256:"):
        raise RuntimeError("GitHub runnerの公式配布物とSHA256を確認できません")
    asset = assets[0]
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "runner.tar.gz"
        digest = hashlib.sha256()
        request = urllib.request.Request(
            asset["browser_download_url"],
            headers={"User-Agent": "ARBW-CI-installer"},
        )
        with urllib.request.urlopen(request, timeout=120) as response, archive.open("wb") as out:
            while block := response.read(1024 * 1024):
                out.write(block)
                digest.update(block)
        if digest.hexdigest() != asset["digest"][7:]:
            raise RuntimeError("GitHub runnerのSHA256が不一致です")
        with tarfile.open(archive) as bundle:
            for item in bundle:
                path = PurePosixPath(item.name)
                if path.is_absolute() or ".." in path.parts:
                    raise RuntimeError("不正なrunnerアーカイブを拒否しました")
            bundle.extractall(root, filter="data")
    print("ARBW_CI_RUNNER_PACKAGE_VERIFIED")
PY
  sudo touch /etc/arbw-ci-isolated
  sudo chmod 0644 /etc/arbw-ci-isolated
  echo "ARBW_CI_VM_PREPARED"
}

register() {
  test -f /etc/arbw-ci-isolated || {
    echo "CI隔離VMの準備が未完了です" >&2; exit 1;
  }
  sudo -u "$RUNNER_USER" docker info >/dev/null
  sudo -u "$RUNNER_USER" test -x "$RUNNER_DIR/config.sh"
  if sudo -u "$RUNNER_USER" test -f "$RUNNER_DIR/.runner"; then
    echo "ARBW_CI_RUNNER_ALREADY_REGISTERED"
  else
    IFS= read -r token
    test "${#token}" -gt 24 || {
      echo "GitHub runnerの登録トークンが不正です" >&2; exit 1;
    }
    sudo -u "$RUNNER_USER" bash -c \
      'cd "$1"; ./config.sh --unattended --url "$2" --token "$3" --name "$4" --labels arbw-ci --work _work --replace' \
      sh "$RUNNER_DIR" "$REPO_URL" "$token" "$RUNNER_NAME"
    unset token
  fi
  # GitHub公式svc.sh installと同様、bin/runsvc.shをrunnerルートに配置する。
  sudo -u "$RUNNER_USER" test -s "$RUNNER_DIR/bin/runsvc.sh"
  sudo -u "$RUNNER_USER" cp "$RUNNER_DIR/bin/runsvc.sh" "$RUNNER_DIR/runsvc.sh"
  sudo -u "$RUNNER_USER" chmod 0755 "$RUNNER_DIR/runsvc.sh"

  sudo tee /etc/systemd/system/arbw-ci-runner.service >/dev/null <<UNIT
[Unit]
Description=ARBW専用 GitHub Actions CI runner
After=network-online.target docker.service
Wants=network-online.target
Requires=docker.service

[Service]
Type=simple
User=$RUNNER_USER
Group=$RUNNER_USER
WorkingDirectory=$RUNNER_DIR
ExecStart=$RUNNER_DIR/runsvc.sh
Restart=always
RestartSec=15
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
UNIT
  sudo systemctl daemon-reload
  sudo systemctl enable --now arbw-ci-runner.service
  sudo systemctl is-active --quiet arbw-ci-runner.service
  echo "ARBW_CI_RUNNER_SERVICE_ACTIVE"
}

case "${1:-}" in
  prepare) prepare ;;
  register) register ;;
  *) echo "使い方: $0 prepare|register" >&2; exit 2 ;;
esac
