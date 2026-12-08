#!/usr/bin/env bash
# 処理: 整列モデル（固定リビジョン）を評価用の作業場所へ取得し、製品が読むsnapshot.jsonを作る。
# 引数: $1 = 作業場所（既定 datasets/pjs-work。Git管理外であること）
# 注意: 製品のダウンロード経路はプロキシを使わないため、評価ではこのスクリプトで先に置く。
#       リビジョンと重みのハッシュは alignment_backend.py の定数から読む（手で写さない）。
#       取得は curl（Hugging Face）。モデル重みはコミットしない。
set -euo pipefail

work="${1:-datasets/pjs-work}"
backend="python/src/open_karaoke_analysis/alignment_backend.py"
model="jonatasgrosman/wav2vec2-large-xlsr-53-japanese"
revision="$(sed -n 's/^REVISION = "\([0-9a-f]*\)".*/\1/p' "$backend")"
weight_sha="$(sed -n 's/^WEIGHT_SHA256 = "\([0-9a-f]*\)".*/\1/p' "$backend")"
if [ -z "$revision" ] || [ -z "$weight_sha" ]; then
  echo "alignment_backend.py から REVISION / WEIGHT_SHA256 を読めません" >&2
  exit 2
fi

dir="$work/models/alignment-ja/$revision"
mkdir -p "$dir"
for name in config.json preprocessor_config.json vocab.json pytorch_model.bin; do
  if [ ! -s "$dir/$name" ]; then
    curl -fsSL -m 1500 "https://huggingface.co/$model/resolve/$revision/$name" -o "$dir/$name.partial"
    mv "$dir/$name.partial" "$dir/$name"
  fi
done

actual="$(sha256sum "$dir/pytorch_model.bin" | cut -d' ' -f1)"
if [ "$actual" != "$weight_sha" ]; then
  echo "重みのSHA-256が一致しません（取得失敗かリビジョン不一致）。ファイルを削除して再実行してください" >&2
  exit 1
fi

# 製品と同じ形のsnapshot.json（各ファイルのSHA-256）を作る。重みは上で検証済み。
python3 - "$dir" "$model" "$revision" <<'PY'
import hashlib, json, sys
from pathlib import Path

directory, model, revision = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
names = ("config.json", "preprocessor_config.json", "vocab.json", "pytorch_model.bin")
def digest(path: Path) -> str:
    # 大きい重みを一度に読まないよう、チャンクで読む。
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


hashes = {n: digest(directory / n) for n in names}
(directory / "snapshot.json").write_text(
    json.dumps({"model": model, "revision": revision, "sha256": hashes}), encoding="utf-8"
)
print("モデルを配置しました:", directory)
PY
