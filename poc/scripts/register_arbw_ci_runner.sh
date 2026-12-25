#!/usr/bin/env bash
# luna macOSからARBW専用CI runnerを別Lima VMに登録する。
# SHAMAN/ARBWの実機runner・本番VM・n8nを変更しない。
set -euo pipefail
REPO=TomomasaSekino/ARBW
# 取得するguestスクリプトのブランチ。マージ後は既定のmainを使う。
BRANCH="${1:-main}"
VM=arbw-ci
RUNNER=luna-arbw-ci

test "$(uname -s)" = Darwin || { echo "luna macOSから実行してください" >&2; exit 1; }
for cmd in gh limactl python3; do command -v "$cmd" >/dev/null || {
  echo "必要なコマンドがありません: $cmd" >&2; exit 1;
}; done
gh auth status >/dev/null 2>&1 || { echo "ghへの認証が必要です" >&2; exit 1; }

# repository単位のrunner。SHAMAN CI runnerには一切触らない。
if gh api "repos/$REPO/actions/runners" --jq '.runners[].name' |
    grep -Fxq "$RUNNER"; then
  echo "既にARBWのrunner名が存在します。重複登録せず状態を表示します。"
  gh api "repos/$REPO/actions/runners" \
    --jq '.runners[] | select(.name=="luna-arbw-ci") | {name,status,labels:[.labels[].name]}'
  exit 0
fi

if ! limactl list | awk -v vm="$VM" 'NR>1 && $1==vm {seen=1} END{exit !seen}'; then
  echo "ARBW CI専用のLima VMを新規作成"
  limactl create -y --name "$VM" --vm-type=qemu --cpus 2 --memory 2 --disk 25 --plain template:default </dev/null
fi
if ! limactl list | awk -v vm="$VM" 'NR>1 && $1==vm && $2=="Running" {seen=1} END{exit !seen}'; then
  limactl start "$VM" </dev/null
fi

# 既存VMであってもホストマウントがあれば実行禁止。
limactl shell "$VM" sh -c \
  'if findmnt -rn -t 9p,virtiofs,fuse.sshfs | grep -q .; then echo "ホストファイル共有があるため拒否" >&2; exit 1; fi' </dev/null

REF=$(gh api "repos/$REPO/git/ref/heads/$BRANCH" --jq '.object.sha')
gh api "repos/$REPO/contents/poc/scripts/install_arbw_ci_guest.sh?ref=$REF" \
  --jq '.content' | base64 -D |
  limactl shell "$VM" sh -c \
    'set -eu; umask 077; cat > "$HOME/arbw-ci-guest-install.sh"; chmod 0700 "$HOME/arbw-ci-guest-install.sh"'

limactl shell "$VM" bash -c \
  'bash "$HOME/arbw-ci-guest-install.sh" prepare' </dev/null

# 期限付き登録トークンはパイプでVMへ渡し、ファイルやログに保存しない。
gh api -X POST "repos/$REPO/actions/runners/registration-token" --jq '.token' |
  limactl shell "$VM" bash -c \
    'bash "$HOME/arbw-ci-guest-install.sh" register'

gh api "repos/$REPO/actions/runners" \
  --jq '.runners[] | select(.name=="luna-arbw-ci") | {name,status,labels:[.labels[].name]}'
echo "ARBW_CI_RUNNER_REGISTERED"
