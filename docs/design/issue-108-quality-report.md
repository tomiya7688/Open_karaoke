# #108 版付き解析品質レポート 設計

> 状態: 108.1 実装（Python純関数とデータ型）、108.2 実装（`song.py`が完了時に`quality_report.json`をworker artifactとして公開。Core/GUI/bundle未接続）。108.3 実装（`repair_planner.py`の純関数`plan_repairs`で再解析計画を決める。実行・Job接続は未実装）。108.4 実装（`repair_executor.py`の`execute_plan`/`finalize_report`。実Adapter・Job接続は未実装。実行時間の上限`max_seconds`を任意指定で追加。CPU/VRAMの上限は未実装）。108.5 のうちCore転送のみ実装（`GET /songs/{id}/quality-report`）。GUI表示は108.5で実装（合成JSONでの契約テストのみ、repair表示は未実装）。108.6aは差分計画と共同再整列への配線まで実装（Job接続は未実装）。108.6の校正は未実装。精度・実歌唱での有効性は主張しない（合成flagでの契約テストのみ）。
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
| 108.3（実装済） | `plan_repairs`: 再解析可能な診断だけを段ごとに区間化・併合・文脈付与し、予算（試行回数・区間数・区間長）超過は理由付きで見送る。起点段の下流閉包を無効化対象にし、計画を指紋付きJSONにする。integrity違反は見送る。CPU/VRAMの上限は108.4の実行時に扱う（未実装）。時間の上限は`execute_plan`の`max_seconds`で実行時だけに掛け、計画には含めない |
| 108.4（実装済） | `execute_plan`: 計画の区間を注入された`run_window`へ委譲し、上限（試行回数）内で未解決区間だけ再実行。区間の失敗・区間外の結果は元flagを保持して他区間を止めない。キャンセルは各区間の前に確認し部分結果を返さない。時間上限（任意、`max_seconds`と注入`clock`）は各区間の前に確認し、超えた区間を`timed_out`として元のflagを保つ。1区間も実行しなかった試行は回数に数えない。区間の実行中は打ち切らない。`local↔song`のsample写像`WindowMap`は範囲外を拒否。`finalize_report`が`kind=repair`・親hash付きで新レポートを組む。実Adapterによる音声切出し・再解析と、Job/artifact公開への接続は未実装 |
| 108.5（Core転送のみ実装済） | `SongLibrary::read_quality_report` と `GET /songs/{id}/quality-report`（認証・版・no-store共通）。無い・未対応版・壊れ・巨大は fail closed（404/422/413）。GUI（`blocked`は「再生は推奨されません」と示すだけで再生は止めない。再生の拒否はCore側の後続。`gui/OpenKaraoke.Client/QualityReportView.cs`、`ICoreApi.GetQualityReportAsync`、`ShellViewModel.Quality`、`MainWindow.axaml`）は再生可否と警告（一意コード→日本語文言、時間範囲、根拠=診断/校正済み/必須）を表示する。404=レポート無しは非表示、未知版・未知playability・不正形は「読めない（再生可否は不明）」と示し、未知コードや不正な行も捨てずに表示する。レポート取得に失敗しても曲の表示は止めない。repair availabilityの表示は実Adapterが無いため未実装。テスト: `gui/OpenKaraoke.Client.Tests/QualityReportTests.cs`、`SongTests.QualityInViewModel`（実GUIの目視・画面キャプチャは未実施） |
| 108.6 | #42非公開セットでの校正・ベースライン比較（`calibrated` を使う唯一の経路） |

## 設計
- 場所: `python/src/open_karaoke_analysis/quality_report.py`（型・検証・直列化・組立の純関数。I/O・時計・乱数なし）。
- 型: `QualityOptions` / `ModelRef` / `InputRef` / `Attempt` / `QualityFlag` / `QualityReport`（すべて frozen dataclass、継承なし）。信号入力: `LyricSegmentSignal` / `AlignmentCoverageSignal` / `BoundarySignal` / `IntegrityCheck`。
- flagコード: `whisper_repeat` `whisper_hallucination` `alignment_low_coverage` `boundary_inconsistent`（診断、`diagnostic`）と `integrity_violation`（`hard_integrity`）。
- 時刻は48 kHz整数sample index（`0 <= start < end`）。秒やモデルhopは持たない。
- `attempt = {pass_index, kind: initial|repair, parent_report_sha256}`。`repair` は親hash必須、`initial` は親を持てない。
- 関数: `build_quality_report`（組立）, `report_to_json`（正規直列化）, `report_from_json`（検証付き読込）, `assess_*`（信号→flag）。
- JSON形: `{format_version, assessor, attempt, inputs[], stage_models[], flags[], playability, warning_codes[], report_sha256}`。`report_sha256` は当該キーを除いた正規JSONのSHA-256。

## 実再解析（歌詞区間の重なりの共同再整列・108.4b）
現在の解析が実際に出すflagは、歌詞区間の重なりによる`boundary_inconsistent`（alignment段）だけです。Whisper反復・整列被覆率は上流が公開するまで評価しません。したがって実再解析は、この1種類を対象にします。

整列被覆率を「点数が閾値以上の文字の割合」で作る案は採りません。PJS（歌声のみ、96曲）で測ると、被覆率0.6未満は伴奏なし・自作伴奏0 dBのどちらでも96/96曲で、曲を区別できません（点数とずれの関係は`docs/dataset_evaluation.md`）。別の信号は、ずれが実際に変わる条件（実音源の伴奏・別の歌手）の測定が揃ってから設計します。

### 重なりの原因と再解析の考え方
整列は歌詞区間（ASR区間）ごとに独立してCTCを解くため、隣り合う区間のASR窓が重なると、整列後の時刻も重なりえます。独立した解の組には順序の保証がありません。隣り合う2区間の文字列をつなげて1本のCTC経路で整列すれば、経路が単調なので、順序と非重複が構成上保証されます。

### 決めたこと
1. **前処理の共有。** 区間の音声読取（sample範囲検査・NaN/無限大の拒否・モノ化・左チャンネル位相打消しの退避・無音/短さの判定・1:3リサンプル）は、初回の整列と再整列で同じ関数を使います。再整列で前処理が変わると、初回との比較が意味を失うためです。1区間だけを再整列した結果が初回の整列結果と一致することをテストで固定します。
2. **窓は区間から決める。** `BoundarySignal`は重なり部分だけなので、再整列の窓は重なる区間（通常は2、連鎖時は最大4）のASR窓の和集合にします。区間は時刻順で、文字が1つも無い区間を含む場合は不採用です（計画器の文脈2秒は使いません）。和集合が30秒、または合計正規化文字数が512を超える場合は、理由付きでスキップして元を保ちます。
3. **共同再整列。** 2区間の文字を連結して和集合の窓で1回CTCを解きます。frameからsampleへの写像は和集合全体で行います。
4. **採用条件（満たさなければ元を保ち`rejected`にする）。**
   - 全文字が整列済みで、各文字のscoreが`min_token_score`以上。
   - 2区間が重ならず、和集合の外へ出ず、窓の外の隣接区間とも重ならない。
   - 2区間の文字scoreの平均が、元の平均を下回らない（元が未整列で平均を持たない場合は、全文字が整列済みであれば採用）。
   flagが消えたことは、結果が良くなった証拠にしません（flagは診断のヒューリスティックです）。
5. **精度の主張。** 採用条件は「悪化させない」ことの保証であり、整列が正しいことの保証ではありません。実歌唱での改善は#42のデータが用意されるまで`Unverified`です。

### 段階
- 108.4b-1（実装済み）: `alignment.py`の共有関数（`read_segment_audio`・`needs_inference`・`segment_emissions`）と、`alignment_repair.py`の`realign_adjacent`（共同再整列と採用判定）。テスト: `python/tests/test_alignment_repair.py`（scripted emission。1区間の再整列が初回の整列と完全一致すること、悪化する結果・窓外の隣接との重なり・無音・語彙外・長すぎる窓の不採用、中断が握りつぶされないこと）。
- 108.4b-2（実装済み）: 整列段の中で共同再整列を行う方式にしました（`stage_options.alignment.joint_realign=true`、既定は無効）。理由は、整列が終わる時点で下流（events/notes）が最初から修復後のalignmentを読むため、曲全体の再実行や`input_sha256`・曲長の再検査が不要で、成果物の同一性が自然に保たれるからです。
  - 無効の時は`joint_realign`キーごと設定から除かれ、成果物・指紋は従来とバイト単位で同一です（テストで固定）。
  - 有効の時は、時刻が重なる隣接行の連なりごとに`repair_overlaps`が`realign_adjacent`を呼び、採用した行だけを差し替えます。採否・理由・比較値・再整列前の区間は`stages/alignment/alignment_repair.json`（kind=joint_realign）へ全グループ分を残します。新artifact名は`song.py`の規則`[A-Za-z0-9_-]+\.(json|wav)`とRustの`valid_suffix`（`stages/<役割>/*.json`）に合います。
  - `song.py`は、採用があれば再整列前の区間で初回レポートを組み、そのhashを親に持つ`kind=repair`のレポートを`quality_report.json`として公開します（採用が無ければ初回レポートのままです）。
  - `execute_plan`・`RepairPlan`との接続は行っていません（今回の修復は整列段内で完結し、予算は1区間の連なり4行・30秒・512文字の上限で縛ります）。計画駆動の再解析へ寄せるかは、他の再解析（Whisper再実行など）が入る時に再検討します。
  - 既知の制約: (1) 重なりが5行以上連鎖するグループは`line_count`で採用せず記録だけ残します（分割はしません）。(2) repairレポートの親hashは、`alignment_repair.json`の再整列前区間と最終の入力から再計算できる診断用レポートのhashです。初回レポート自体は公開artifactにしていません（Rustの`valid_suffix`が`quality_report.json`以外のルート名を許さないため）。公開が要る場合はCore側の変更を伴います。(3) score済みの行は、他の行が未整列でも悪化させません（行単位の基準で比較）。
  - GUI（108.5）は`attempt.kind=repair`のレポートに「一部を再解析した結果（正しさは保証されません）」の注記を出します。`attempt`が不正な形なら再整列を主張しません。
  - `onset_timing`を有効にした整列では、`aligned`が「全文字がscore閾値以上」を意味しなくなります。品質の判定でscoreの下限を前提にする場合は、行のフラグ`onset_timing`と文字ごとの`score`を見る必要があります（現在の品質レポートはscoreの下限を前提にしていません）。
  - 実モデルでの精度は未検証です（scripted emissionでの契約テストのみ）。

## 差分だけの再解析計画（108.6a）
要約: 前回のレポートから変わった指摘だけを再解析の対象にします。`plan_repairs`の省略可能な引数`previous`で指定します。

- `previous`には、再解析を試し終えたレポートを渡します（`finalize_report`の結果など）。省略時の計画は従来と同じです。
- 指摘の全項目（コード・段・範囲・校正状態・値）が前回にもあれば区間を作らず、`skipped`に理由`unchanged`で残します。
- 評価器（閾値を含む）・入力artifact・段モデルのどれかが前回と違う場合は、差分を取らず全指摘を対象にします。古い結果を使い回さないためです。
- 変わった指摘の区間の文脈に、変わっていない同じ段の指摘が入る場合は、`execute_plan`がその指摘も再評価します。
- 実行の配線: `alignment_repair.run_planned_realignment`が、計画のalignment区間に重なる行だけを再整列（`realign_adjacent`）へ渡します。接続先は、実在する再解析の実行口がこれだけで、整列段の`repair_overlaps`と同じ呼び方になるため選びました。
- 不採用や対象が2行未満の区間は元の行と指摘を保ちます。文脈だけに入る指摘と、alignment以外の段の区間は変えません。
- 未確認: `song.py`・Jobからの呼び出しは未接続です。テストは偽の実行関数と合成flagだけで、実音声・実モデルでは未検証です。

## 識別子の取り決め
- `parent_report_sha256` と `RepairPlan.input_fingerprint` は親レポートの `report_sha256`（`QualityReport.sha256()`）と一致させる。`execute_plan` は別レポート用の計画を拒否する。
- `ModelRef.model_id` はAdapterの`info.id`をそのまま保持する（ハイフン可）。`options_sha256`は`*_artifact`を除いた正規JSONで、同じ曲・設定ならjobが違っても出力が一致する。

## 守る規則
48 kHz整数、日本語宣言コメント、継承禁止、モデル/校正を推測しない（未公開値はnull）、数値精度を主張しない。

## 未決事項
- `calibrated` の `calibration_id` の発行元と、#42データでの検証手順（108.6）。
