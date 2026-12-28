//! 製品CoreのTCP受付。接続総数とrequest headerの受信時間を制限してから製品routerへ渡す。

use std::{io, sync::Arc, time::Duration};

use axum::Router;
use hyper::server::conn::http1;
use hyper_util::{
    rt::{TokioIo, TokioTimer},
    service::TowerToHyperService,
};
use tokio::{net::TcpListener, sync::Semaphore};

/// {
///   責務: `ServerLimits`: TCP受付の上限値をまとめる,
///   フィールド: [
///     `max_connections`: 同時に保持するTCP接続数の上限,
///     `header_timeout`: request headerの受信(keep-aliveの次要求待ちを含む)の制限時間
///   ]
/// }
#[derive(Clone, Copy)]
pub(crate) struct ServerLimits {
    pub(crate) max_connections: usize,
    pub(crate) header_timeout: Duration,
}

impl Default for ServerLimits {
    /// {
    ///   責務: `default`: 製品の既定値を返す,
    ///   処理: [同時HTTP処理64件とSSE接続を収容できる128接続、header受信30秒を設定する],
    ///   引数: [],
    ///   戻り値: 既定の`ServerLimits`
    /// }
    fn default() -> Self {
        Self {
            max_connections: 128,
            header_timeout: Duration::from_secs(30),
        }
    }
}

/// {
///   責務: `serve`: 上限付きでHTTP/1接続を受け付ける,
///   処理: [
///     接続を受け付ける。一時的でない受付エラーは1秒待って再試行する,
///     接続枠が無ければ応答せず直ちに閉じる,
///     header受信の制限時間を付けて接続を処理し、接続終了で枠を返す
///   ],
///   引数: [listener: bind済みのlistener, router: 認証を適用済みの製品router, limits: 上限値],
///   戻り値: 戻らない(呼び出し側がfutureを破棄して停止する)
/// }
pub(crate) async fn serve(listener: TcpListener, router: Router, limits: ServerLimits) -> ! {
    let connections = Arc::new(Semaphore::new(limits.max_connections));
    loop {
        let stream = match listener.accept().await {
            Ok((stream, _)) => stream,
            Err(error) => {
                if !matches!(
                    error.kind(),
                    io::ErrorKind::ConnectionAborted
                        | io::ErrorKind::ConnectionReset
                        | io::ErrorKind::ConnectionRefused
                ) {
                    tokio::time::sleep(Duration::from_secs(1)).await;
                }
                continue;
            }
        };
        let Ok(permit) = Arc::clone(&connections).try_acquire_owned() else {
            continue;
        };
        let service = TowerToHyperService::new(router.clone());
        tokio::spawn(async move {
            // 切断・timeoutは接続単位の終了として扱う(秘密を含みうるためログへ出さない)。
            let _ = http1::Builder::new()
                .timer(TokioTimer::new())
                .header_read_timeout(limits.header_timeout)
                .serve_connection(TokioIo::new(stream), service)
                .await;
            drop(permit);
        });
    }
}

#[cfg(test)]
mod tests {
    use axum::routing::get;
    use tokio::{
        io::{AsyncReadExt, AsyncWriteExt},
        net::TcpStream,
    };

    use super::*;

    const REQUEST: &[u8] = b"GET / HTTP/1.1\r\nhost: 127.0.0.1\r\n\r\n";

    /// {
    ///   責務: `start`: 指定した上限で試験用サーバを起動する,
    ///   処理: [空きポートへbindし、`serve`をtaskで動かす],
    ///   引数: [limits: 上限値],
    ///   戻り値: 接続先address
    /// }
    async fn start(limits: ServerLimits) -> std::net::SocketAddr {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let router = Router::new().route("/", get(|| async { "ok" }));
        tokio::spawn(async move { serve(listener, router, limits).await });
        address
    }

    /// {
    ///   責務: `exchange`: 要求を1件送り、最初の応答片を読む,
    ///   処理: [送信と受信の失敗は0byteとして扱う],
    ///   引数: [stream: 接続済みstream],
    ///   戻り値: 受信byte数(閉じられた場合は0)
    /// }
    async fn exchange(stream: &mut TcpStream) -> usize {
        let mut buffer = [0_u8; 1024];
        if stream.write_all(REQUEST).await.is_err() {
            return 0;
        }
        tokio::time::timeout(Duration::from_secs(5), stream.read(&mut buffer))
            .await
            .unwrap()
            .unwrap_or(0)
    }

    /// {
    ///   責務: `connection_limit_closes_overflow_and_recovers`: 接続上限の超過切断と枠の返却を確認する,
    ///   処理: [1接続を保持して2本目が閉じられること、解放後に受け付けることを確認する],
    ///   引数: [],
    ///   戻り値: なし
    /// }
    #[tokio::test]
    async fn connection_limit_closes_overflow_and_recovers() {
        let address = start(ServerLimits {
            max_connections: 1,
            ..ServerLimits::default()
        })
        .await;
        let mut first = TcpStream::connect(address).await.unwrap();
        assert!(exchange(&mut first).await > 0);
        let mut second = TcpStream::connect(address).await.unwrap();
        assert_eq!(exchange(&mut second).await, 0);
        drop(first);
        let mut recovered = 0;
        for _ in 0..100 {
            let mut next = TcpStream::connect(address).await.unwrap();
            recovered = exchange(&mut next).await;
            if recovered > 0 {
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        assert!(recovered > 0);
    }

    /// {
    ///   責務: `header_timeout_closes_slow_and_idle_connections`: 未完headerと放置接続が閉じることを確認する,
    ///   処理: [途中までのheader、無送信、応答後の放置がそれぞれ切断されることを確認する],
    ///   引数: [],
    ///   戻り値: なし
    /// }
    #[tokio::test]
    async fn header_timeout_closes_slow_and_idle_connections() {
        let address = start(ServerLimits {
            header_timeout: Duration::from_millis(200),
            ..ServerLimits::default()
        })
        .await;
        for (sent, completes) in [
            (&b"GET / HTTP/1.1\r\n"[..], false),
            (b"", false),
            (REQUEST, true),
        ] {
            let mut stream = TcpStream::connect(address).await.unwrap();
            stream.write_all(sent).await.unwrap();
            let mut received = Vec::new();
            // 制限時間内にサーバ側から閉じられなければ失敗する。
            let _ = tokio::time::timeout(Duration::from_secs(5), stream.read_to_end(&mut received))
                .await
                .unwrap();
            assert_eq!(received.starts_with(b"HTTP/1.1 200"), completes);
        }
    }
}
