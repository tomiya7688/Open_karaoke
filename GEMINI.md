@AGENTS.md

# Gemini / Antigravity 専用ルール・効率的開発運用

共通規則は [AGENTS.md](AGENTS.md) を正本とし、ここには Gemini / Antigravity でトークン使用量と開発速度を最適化するための固有運用を定義する。

## 1. ドライブと環境変数（Windows ローカル）

- **Eドライブ（作業用）**:
  - git worktree は必ず `E:/projects/worktrees/<topic>/Open_karaoke` に作成する。
  - テストやビルドの一時ディレクトリ（`TMP`, `TEMP`, `TMPDIR`）が C ドライブを向いて `PermissionError` や容量圧迫を起こす場合は、コマンド内で `$env:TMP="E:\temp"; $env:TEMP="E:\temp"` のように E ドライブへ向ける。
- **F・Gドライブ（ソフト・重いデータ）**:
  - モデル重み・大規模データセット・外部ツール・キャッシュ等の重いデータは F または G ドライブに配置する。
- **Cドライブ**: 可能な限り書き込まない・作業ディレクトリにしない。

## 2. 使用量と速度の最適化ルール

1. **一括（バッチ）実行**:
   - 独立した読み取り（`read_file`）や調査コマンドは 1 ターンに並列発行する。
   - ファイルを読む前に `rg` / `git grep -n` で対象行を絞り、`StartLine` / `EndLine` を指定して必要な範囲だけ読む。
   - 大量出力や長いテストは `scripts/` の専用スクリプトで要約出力させ、生ログ全文をコンテキストに読まない。
2. **補助スクリプトの活用と整備**:
   - PR・リモートブランチ棚卸し: `python scripts/triage_branches.py [--prs] [--branches] [--fails]`
   - 2回以上繰り返す調査・統合・検証作業は、都度ワンライナーを書かず `scripts/` へ補助スクリプトとして追加する（PowerShell のクォート崩れも防げる）。
3. **サブエージェントの使い分け**:
   - 広範囲のコードベース調査・複数ファイル探索は `research` サブエージェントへ委譲し、結論だけを受け取る。
   - 独立した複数スライスの実装・テスト修正を並列化したい場合は `invoke_subagent`（`self` または適切な Role、`Workspace: "branch"` または専用 worktree）を活用する。
   - 1〜2 ファイルの明確な編集は直接行い、無駄なオーバーヘッドを避ける。
4. **効率的な開発スキル**:
   - PR 整理・欠損機能の実装手順は `.agents/skills/open-karaoke-efficient-dev/SKILL.md` を参照する。

## 3. コミット・PR・報告

- ユーザーへの応答・報告・設計書・JSON-like 宣言コメントは日本語で簡潔に記述する。
- 署名・著作権表記の新規追加は「Tomiya」とし、コミット・PR 本文にモデル識別子を含めない。
- 確認できたコマンド・SHA・結果だけを報告し、未検証範囲は `Unverified` と明記する。
