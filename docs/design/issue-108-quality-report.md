# #108 版付き解析品質レポート 設計

> 状態: 108.1 実装（Python純関数とデータ型）、108.2 実装（`song.py`が完了時に`quality_report.json`をworker artifactとして公開。Core/GUI/bundle未接続）。108.3 実装（`repair_planner.py`の純関数`plan_repairs`で再解析計画を決める。実行・Job接続は未実装）。108.4 実装（`repair_executor.py`の`execute_plan`/`finalize_report`。実Adapter・Job接続は未実装）。108.5 のうちCore転送のみ実装（`GET /songs/{id}/quality-report`）。GUI表示は108.5で実装（合成JSONでの契約テストのみ、repair表示は未実装）。108.6は未実装。精度・実歌唱での有効性は主張しない（合成flagでの契約テストのみ）。
> 上位設計は [quality_and_ux_design.md](../quality_and_ux_design.md)（PR #139 で統合済み）。衝突時は同書へ追随する。

## 目的
構造的に正しいだけで不正確な解析出力を、成功/失敗とは別の「品質状態」として版付きで記録する。再解析(RepairPlanner)の入力になる土台を、Core/GUIに依存しない自己完結した層として先に作る。

## 受入条件（Issue #108 と依頼から番号化）
1. `quality_report` は `format_version` 付きの版付きデータ型とJSON形式を持つ。未知の版・未知のキー・重複キー・型違いは `QualityReportError` で拒否する（fail closed）。
2. 次を記録する: assessor(model/weights/options とその `options_sha256`)、各段のモデル参照、入力artifactの名前・版・SHA-256、flagごとのsample範囲（48 kHz整数）、診断名、校正状態、処理出典(attempt)。
3. 校正状態 `hard_integrity` / `diagnostic` / `calibrated` を分離する。`calibrated` は `calibration_id` が必須、他は `calibration_id` を持てない。`hard_integrity` は `heuristic_score` を持てない。
4. 不正なSHA-256（64桁小文字16進数以外）と、`report_sha256` 不一致は読込時に拒否する。
5. 品質警告は解析成功とは別の状態: レポートは成功/失敗を表さず `playability` = `playable` / `playable_with_warnings` / `blocked` だけを持つ。`blocked` は `hard_integrity` flag（必須契約違反）があるときだけ。診断警告は `playable_with_warnings` 止まり。`playability` と `warning_codes` は導出値で、読込時に再計算して一致を要求する。
6. 0..1 heuristic は `heuristic_score` と呼び、`probability`/`confidence` 等のキーを許さない。確率として扱ってよいのは `calibrated` のflagに限り、それでもキー名は変えない。
7. 同じ入力+設定で出力バイト列が決定的（キー順固定、flagの正規ソート、`ensure_ascii=False`、NaN/Infの拒否）。
8. 合成flag入力（Whisper repeat/hallucination、alignment低coverage、境界不整合、上流のintegrity検査結果）から純関数でレポートを組める。閾値は版付き `QualityOptions` に置き `options_sha256` へ反映する。

## 非目標（後続スライス）
| スライス | 内容 |
|---|---|
| 108.2（実装済） | `song.py`の`_quality_report`が、検証済み歌詞区間の重なり(boundary)だけを診断し、歌詞・音符artifactのhash、各段のモデル参照(未公開の重みhashはnull)を付けて`quality_report.json`を結果の直前に公開。Whisper反復・整列被覆率は上流が値を出すまで評価しない。SongBundleには入れない。Coreの取り込み検査（結果以外の公開artifactは全てprovenance資産）に合わせ、`assets`へ`provenance/quality_report.json`として含め、Rustの`valid_suffix`が許可する |
| 108.3（実装済） | `plan_repairs`: 再解析可能な診断だけを段ごとに区間化・併合・文脈付与し、予算（試行回数・区間数・区間長）超過は理由付きで見送る。起点段の下流閉包を無効化対象にし、計画を指紋付きJSONにする。integrity違反は見送る。CPU/VRAM/時間の上限とキャンセルは108.4の実行時に扱う |
| 108.4（実装済） | `execute_plan`: 計画の区間を注入された`run_window`へ委譲し、上限（試行回数）内で未解決区間だけ再実行。区間の失敗・区間外の結果は元flagを保持して他区間を止めない。キャンセルは各区間の前に確認し部分結果を返さない。`local↔song`のsample写像`WindowMap`は範囲外を拒否。`finalize_report`が`kind=repair`・親hash付きで新レポートを組む。実Adapterによる音声切出し・再解析と、Job/artifact公開への接続は未実装 |
| 108.5（Core転送のみ実装済） | `SongLibrary::read_quality_report` と `GET /songs/{id}/quality-report`（認証・版・no-store共通）。無い・未対応版・壊れ・巨大は fail closed（404/422/413）。GUI（`blocked`は「再生は推奨されません」と示すだけで再生は止めない。再生の拒否はCore側の後続。`gui/OpenKaraoke.Client/QualityReportView.cs`、`ICoreApi.GetQualityReportAsync`、`ShellViewModel.Quality`、`MainWindow.axaml`）は再生可否と警告（一意コード→日本語文言、時間範囲、根拠=診断/校正済み/必須）を表示する。404=レポート無しは非表示、未知版・未知playability・不正形は「読めない（再生可否は不明）」と示し、未知コードや不正な行も捨てずに表示する。レポート取得に失敗しても曲の表示は止めない。repair availabilityの表示は実Adapterが無いため未実装。テスト: `gui/OpenKaraoke.Client.Tests/QualityReportTests.cs`、`SongTests.QualityInViewModel`（実GUIの目視・画面キャプチャは未実施） |
| 108.6 | #42権利処理済みセットでの校正・ベースライン比較（`calibrated` を使う唯一の経路） |

## 設計
- 場所: `python/src/open_karaoke_analysis/quality_report.py`（型・検証・直列化・組立の純関数。I/O・時計・乱数なし）。
- 型: `QualityOptions` / `ModelRef` / `InputRef` / `Attempt` / `QualityFlag` / `QualityReport`（すべて frozen dataclass、継承なし）。信号入力: `LyricSegmentSignal` / `AlignmentCoverageSignal` / `BoundarySignal` / `IntegrityCheck`。
- flagコード: `whisper_repeat` `whisper_hallucination` `alignment_low_coverage` `boundary_inconsistent`（診断、`diagnostic`）と `integrity_violation`（`hard_integrity`）。
- 時刻は48 kHz整数sample index（`0 <= start < end`）。秒やモデルhopは持たない。
- `attempt = {pass_index, kind: initial|repair, parent_report_sha256}`。`repair` は親hash必須、`initial` は親を持てない。
- 関数: `build_quality_report`（組立）, `report_to_json`（正規直列化）, `report_from_json`（検証付き読込）, `assess_*`（信号→flag）。
- JSON形: `{format_version, assessor, attempt, inputs[], stage_models[], flags[], playability, warning_codes[], report_sha256}`。`report_sha256` は当該キーを除いた正規JSONのSHA-256。

## 識別子の取り決め
- `parent_report_sha256` と `RepairPlan.input_fingerprint` は親レポートの `report_sha256`（`QualityReport.sha256()`）と一致させる。`execute_plan` は別レポート用の計画を拒否する。
- `ModelRef.model_id` はAdapterの`info.id`をそのまま保持する（ハイフン可）。`options_sha256`は`*_artifact`を除いた正規JSONで、同じ曲・設定ならjobが違っても出力が一致する。

## 守る規則
48 kHz整数、日本語宣言コメント、継承禁止、モデル/校正を推測しない（未公開値はnull）、数値精度を主張しない。

## 未決事項
- `calibrated` の `calibration_id` の発行元と、#42データでの検証手順（108.6）。
