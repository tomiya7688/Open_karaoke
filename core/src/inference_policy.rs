//! 重い推論の資源方針の設定面(Issue #43 43.3)。
//!
//! 既定は現行挙動(優先度は継承・同時数は無制限)のまま。実機比較(43.5/H)で効果が
//! 確認されるまで既定を変えない。audio callbackからは参照しない。

use std::num::NonZeroUsize;

/// オフライン推論に使わせず、リアルタイム音声用に残す論理CPU数(実測前の暫定値)。
const REALTIME_RESERVED_CPUS: usize = 1;

/// Windowsの `BELOW_NORMAL_PRIORITY_CLASS`。
#[cfg(windows)]
const BELOW_NORMAL_PRIORITY_CLASS: u32 = 0x0000_4000;
/// Windowsの `IDLE_PRIORITY_CLASS`。
#[cfg(windows)]
const IDLE_PRIORITY_CLASS: u32 = 0x0000_0040;

/// {
///   責務: [`WorkerPriority`: Python worker子プロセスのOS優先度方針]
///   フィールド: [`Inherit`: 親の優先度を継承(既定), `BelowNormal`: 通常より低い, `Idle`: 最低]
/// }
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum WorkerPriority {
    #[default]
    Inherit,
    BelowNormal,
    Idle,
}

impl WorkerPriority {
    /// {
    ///   責務: [`parse`: 設定文字列を優先度方針へ変換する。範囲外は暗黙に丸めず拒否する]
    ///   処理: [1: 前後の空白を除き小文字化する, 2: `inherit` `below_normal` `idle` のいずれかに一致させる, 3: 他はエラー]
    ///   引数: [text: 設定値]
    ///   戻り値: [`Result<Self, String>`: 不正値は理由付きのエラー]
    /// }
    ///
    /// # Errors
    /// 取り得る値以外のとき、受理できる値を示すエラーを返す。
    pub fn parse(text: &str) -> Result<Self, String> {
        match text.trim().to_ascii_lowercase().as_str() {
            "inherit" => Ok(Self::Inherit),
            "below_normal" => Ok(Self::BelowNormal),
            "idle" => Ok(Self::Idle),
            other => Err(format!(
                "worker_priority must be inherit, below_normal or idle (got {other:?})"
            )),
        }
    }

    /// {
    ///   責務: [`effective`: 実行環境で有効な優先度を返す。Windows以外はinheritのみ有効]
    ///   処理: [1: Windowsならそのまま返す, 2: それ以外でinherit以外ならinheritに落として警告文を返す]
    ///   引数: []
    ///   戻り値: [`(Self, Option<String>)`: 有効な方針と、落とした場合の警告文]
    /// }
    #[must_use]
    pub fn effective(self) -> (Self, Option<String>) {
        if cfg!(windows) || self == Self::Inherit {
            return (self, None);
        }
        (
            Self::Inherit,
            Some(format!(
                "worker_priority {self:?} is only supported on Windows; using inherit"
            )),
        )
    }

    /// {
    ///   責務: [`creation_flags`: 子プロセス起動時にWindowsへ渡すpriority classフラグを返す]
    ///   処理: [1: Windowsなら方針に対応するフラグを返す, 2: inheritと非Windowsは0]
    ///   引数: []
    ///   戻り値: [`u32`: inheritまたは非Windowsは0]
    /// }
    #[must_use]
    pub fn creation_flags(self) -> u32 {
        #[cfg(windows)]
        {
            match self {
                Self::Inherit => 0,
                Self::BelowNormal => BELOW_NORMAL_PRIORITY_CLASS,
                Self::Idle => IDLE_PRIORITY_CLASS,
            }
        }
        #[cfg(not(windows))]
        {
            0
        }
    }
}

/// {
///   責務: [`parse_max_heavy_jobs`: 重いJobの同時数設定を解釈する]
///   処理: [1: unlimited(大小無視)は制限なし(None), 2: 1以上の整数は上限, 3: 0・負数・数値以外は拒否]
///   引数: [text: 設定値]
///   戻り値: [`Result<Option<NonZeroUsize>, String>`: Noneは無制限]
/// }
///
/// # Errors
/// 0・負数・数値以外のとき、受理できる値を示すエラーを返す。
pub fn parse_max_heavy_jobs(text: &str) -> Result<Option<NonZeroUsize>, String> {
    let text = text.trim();
    if text.eq_ignore_ascii_case("unlimited") {
        return Ok(None);
    }
    text.parse::<NonZeroUsize>().map(Some).map_err(|_| {
        format!("max_concurrent_heavy_jobs must be an integer >= 1 or unlimited (got {text:?})")
    })
}

/// {
///   責務: [`offline_inference_thread_limit`: リアルタイム音声用の枠を除いたオフライン推論のスレッド数上限を返す]
///   処理: [1: 論理CPU数から音声用の予約数を引く, 2: 予約後に残らない場合も推論が進むよう1を下限にする]
///   引数: [`logical_cpus`: 論理CPU数]
///   戻り値: [`NonZeroUsize`: 推論に使うスレッド数の上限]
///   補足: [純粋関数。`parse_offline_threads`のautoが使う。既定では適用されず、`OPEN_KARAOKE_OFFLINE_THREADS`設定時だけworkerへ渡す]
/// }
#[must_use]
pub fn offline_inference_thread_limit(logical_cpus: NonZeroUsize) -> NonZeroUsize {
    NonZeroUsize::new(logical_cpus.get().saturating_sub(REALTIME_RESERVED_CPUS))
        .unwrap_or(NonZeroUsize::MIN)
}

/// {
///   責務: [`parse_offline_threads`: オフライン推論のスレッド数設定を解釈する。autoは予約後の上限を使う]
///   処理: [1: auto(大小・空白無視)は`offline_inference_thread_limit`の値, 2: 1以上かつ論理CPU数以下の整数を受理, 3: 0・負数・論理CPU超過・非数値は拒否]
///   引数: [text: 設定値, `logical_cpus`: 論理CPU数]
///   戻り値: [`Result<NonZeroUsize, String>`: 推論に渡すスレッド数]
/// }
///
/// # Errors
/// 取り得る値以外のとき、受理できる値を示すエラーを返す。
pub fn parse_offline_threads(
    text: &str,
    logical_cpus: NonZeroUsize,
) -> Result<NonZeroUsize, String> {
    let text = text.trim();
    if text.eq_ignore_ascii_case("auto") {
        return Ok(offline_inference_thread_limit(logical_cpus));
    }
    match text.parse::<NonZeroUsize>() {
        Ok(threads) if threads <= logical_cpus => Ok(threads),
        _ => Err(format!(
            "offline_threads must be auto or an integer from 1 to {} (got {text:?})",
            logical_cpus.get()
        )),
    }
}

/// {
///   責務: [`WORKER_THREAD_ENV_VARS`: worker子プロセスへスレッド数を渡す環境変数名の一覧]
///   フィールド: [OpenMP・MKL・OpenBLAS・NumExprの各スレッド数変数]
/// }
pub const WORKER_THREAD_ENV_VARS: [&str; 4] = [
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
];

#[cfg(test)]
mod tests {
    use super::*;

    /// {
    ///   責務: [`priority_parses_all_values_and_rejects_others`: 取り得る3値の解析と範囲外の拒否を検証する]
    ///   処理: [1: 大小・空白を無視して3値を受理, 2: 範囲外を拒否, 3: 既定はinherit]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn priority_parses_all_values_and_rejects_others() {
        assert_eq!(
            WorkerPriority::parse("inherit"),
            Ok(WorkerPriority::Inherit)
        );
        assert_eq!(
            WorkerPriority::parse(" Below_Normal "),
            Ok(WorkerPriority::BelowNormal)
        );
        assert_eq!(WorkerPriority::parse("IDLE"), Ok(WorkerPriority::Idle));
        for bad in ["", "high", "realtime", "below-normal"] {
            assert!(WorkerPriority::parse(bad).is_err(), "{bad}");
        }
        assert_eq!(WorkerPriority::default(), WorkerPriority::Inherit);
    }

    /// {
    ///   責務: [`inherit_is_always_effective_without_warning`: inheritは全OSで警告なしに有効でフラグ0であることを検証する]
    ///   処理: [1: effectiveが同値と警告なしを返す, 2: `creation_flags`が0]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn inherit_is_always_effective_without_warning() {
        assert_eq!(
            WorkerPriority::Inherit.effective(),
            (WorkerPriority::Inherit, None)
        );
        assert_eq!(WorkerPriority::Inherit.creation_flags(), 0);
    }

    /// {
    ///   責務: [`non_inherit_priority_is_platform_gated`: inherit以外はWindowsだけで有効になることを検証する]
    ///   処理: [1: Windowsでは有効とフラグ値を確認, 2: それ以外はinheritへ落ちて警告とフラグ0]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn non_inherit_priority_is_platform_gated() {
        let (effective, warning) = WorkerPriority::Idle.effective();
        if cfg!(windows) {
            assert_eq!(effective, WorkerPriority::Idle);
            assert!(warning.is_none());
            assert_eq!(WorkerPriority::Idle.creation_flags(), 0x40);
            assert_eq!(WorkerPriority::BelowNormal.creation_flags(), 0x4000);
        } else {
            assert_eq!(effective, WorkerPriority::Inherit);
            assert!(warning.is_some());
            assert_eq!(WorkerPriority::Idle.creation_flags(), 0);
        }
    }

    /// {
    ///   責務: [`max_heavy_jobs_accepts_unlimited_or_positive_integer`: 同時数設定がunlimitedか1以上の整数だけを受理することを検証する]
    ///   処理: [1: unlimitedは無制限, 2: 正の整数は上限, 3: 0・負数・非数値を拒否]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn max_heavy_jobs_accepts_unlimited_or_positive_integer() {
        assert_eq!(parse_max_heavy_jobs("unlimited"), Ok(None));
        assert_eq!(parse_max_heavy_jobs(" UNLIMITED "), Ok(None));
        assert_eq!(parse_max_heavy_jobs("1"), Ok(NonZeroUsize::new(1)));
        assert_eq!(parse_max_heavy_jobs("4"), Ok(NonZeroUsize::new(4)));
        for bad in ["0", "-1", "", "two", "1.5"] {
            assert!(parse_max_heavy_jobs(bad).is_err(), "{bad}");
        }
    }

    /// {
    ///   責務: [`thread_limit_reserves_realtime_cpu_and_never_reaches_zero`: 音声用の予約と下限1を検証する]
    ///   処理: [1: 1と2の論理CPUは上限1, 2: それより多い場合は予約分を引く, 3: 最大値でも溢れない]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn thread_limit_reserves_realtime_cpu_and_never_reaches_zero() {
        for (cpus, expected) in [
            (1, 1),
            (2, 1),
            (3, 2),
            (16, 15),
            (usize::MAX, usize::MAX - 1),
        ] {
            let cpus = NonZeroUsize::new(cpus).expect("nonzero");
            assert_eq!(offline_inference_thread_limit(cpus).get(), expected);
        }
    }

    /// {
    ///   責務: [`offline_threads_parses_auto_and_bounded_integers`: auto・論理CPU以内の整数の受理と範囲外の拒否を検証する]
    ///   処理: [1: autoは予約後の上限を返す, 2: 1以上・論理CPU以下の整数を受理, 3: 0・負数・論理CPU超過・非数値を拒否]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn offline_threads_parses_auto_and_bounded_integers() {
        let cpus = NonZeroUsize::new(8).expect("nonzero");
        let seven = NonZeroUsize::new(7).expect("nonzero");
        let three = NonZeroUsize::new(3).expect("nonzero");
        let eight = NonZeroUsize::new(8).expect("nonzero");
        assert_eq!(parse_offline_threads("auto", cpus), Ok(seven));
        assert_eq!(parse_offline_threads(" AUTO ", cpus), Ok(seven));
        assert_eq!(parse_offline_threads("3", cpus), Ok(three));
        assert_eq!(parse_offline_threads("8", cpus), Ok(eight));
        for bad in ["0", "-1", "", "9", "two", "1.5"] {
            assert!(parse_offline_threads(bad, cpus).is_err(), "{bad}");
        }
    }
}
