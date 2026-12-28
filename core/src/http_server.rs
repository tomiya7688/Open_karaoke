//! 製品CoreのTCP受付。接続総数、request headerの受信時間、応答の書込み停滞時間を制限してから製品routerへ渡す。

use std::{
    future::Future,
    io,
    pin::Pin,
    sync::Arc,
    task::{Context, Poll},
    time::Duration,
};

use axum::Router;
use hyper::server::conn::http1;
use hyper_util::{
    rt::{TokioIo, TokioTimer},
    service::TowerToHyperService,
};
use tokio::{
    io::{AsyncRead, AsyncWrite, ReadBuf},
    net::TcpListener,
    sync::Semaphore,
    time::Sleep,
};

/// {
///   責務: `ServerLimits`: TCP受付の上限値をまとめる,
///   フィールド: [
///     `max_connections`: 同時に保持するTCP接続数の上限,
///     `header_timeout`: request headerの受信(keep-aliveの次要求待ちを含む)の制限時間,
///     `write_timeout`: 応答の書込みが1byteも進まない状態を許す時間の上限
///   ]
/// }
#[derive(Clone, Copy)]
pub(crate) struct ServerLimits {
    pub(crate) max_connections: usize,
    pub(crate) header_timeout: Duration,
    pub(crate) write_timeout: Duration,
}

impl Default for ServerLimits {
    /// {
    ///   責務: `default`: 製品の既定値を返す,
    ///   処理: [同時HTTP処理64件とSSE接続を収容できる128接続、header受信30秒、書込み停滞30秒を設定する],
    ///   引数: [],
    ///   戻り値: 既定の`ServerLimits`
    /// }
    fn default() -> Self {
        Self {
            max_connections: 128,
            header_timeout: Duration::from_secs(30),
            write_timeout: Duration::from_secs(30),
        }
    }
}

/// {
///   責務: `WriteTimeout`: 読まないclientへの書込み停滞を打ち切るstream包装,
///   フィールド: [
///     `inner`: 包装するstream,
///     `limit`: 書込みが進まない状態を許す時間,
///     `stalled`: 書込みが待ちになってからの計時(進んでいる間はNone)
///   ],
///   補足: [応答全体の時間は制限しない。送るdataが無い間のSSEは計時しない]
/// }
struct WriteTimeout<S> {
    inner: S,
    limit: Duration,
    stalled: Option<Pin<Box<Sleep>>>,
}

impl<S> WriteTimeout<S> {
    /// {
    ///   責務: `guard`: 書込み結果に停滞時間の上限を適用する,
    ///   処理: [完了なら計時を解除する, 待ちなら計時を始め、上限を超えたら失敗にする],
    ///   引数: [cx: taskのcontext, result: 内側のstreamの書込み結果],
    ///   戻り値: 内側の結果、または`TimedOut`エラー
    /// }
    fn guard(
        &mut self,
        cx: &mut Context<'_>,
        result: Poll<io::Result<usize>>,
    ) -> Poll<io::Result<usize>> {
        if result.is_ready() {
            self.stalled = None;
            return result;
        }
        let limit = self.limit;
        let stalled = self
            .stalled
            .get_or_insert_with(|| Box::pin(tokio::time::sleep(limit)));
        stalled
            .as_mut()
            .poll(cx)
            .map(|()| Err(io::ErrorKind::TimedOut.into()))
    }
}

impl<S: AsyncRead + Unpin> AsyncRead for WriteTimeout<S> {
    /// {
    ///   責務: `poll_read`: 受信を内側のstreamへ委ねる,
    ///   処理: [制限を加えずに委譲する],
    ///   引数: [cx: taskのcontext, buffer: 受信先],
    ///   戻り値: 内側の受信結果
    /// }
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buffer: &mut ReadBuf<'_>,
    ) -> Poll<io::Result<()>> {
        Pin::new(&mut self.inner).poll_read(cx, buffer)
    }
}

impl<S: AsyncWrite + Unpin> AsyncWrite for WriteTimeout<S> {
    /// {
    ///   責務: `poll_write`: 停滞上限付きで書き込む,
    ///   処理: [内側へ書き込み、`guard`を適用する],
    ///   引数: [cx: taskのcontext, data: 送信data],
    ///   戻り値: 書込みbyte数またはエラー
    /// }
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        data: &[u8],
    ) -> Poll<io::Result<usize>> {
        let result = Pin::new(&mut self.inner).poll_write(cx, data);
        self.guard(cx, result)
    }

    /// {
    ///   責務: `poll_write_vectored`: 停滞上限付きで複数bufferを書き込む,
    ///   処理: [内側へ書き込み、`guard`を適用する],
    ///   引数: [cx: taskのcontext, data: 送信buffer列],
    ///   戻り値: 書込みbyte数またはエラー
    /// }
    fn poll_write_vectored(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        data: &[io::IoSlice<'_>],
    ) -> Poll<io::Result<usize>> {
        let result = Pin::new(&mut self.inner).poll_write_vectored(cx, data);
        self.guard(cx, result)
    }

    /// {
    ///   責務: `is_write_vectored`: 内側のvectored書込み対応を伝える,
    ///   処理: [内側へ問い合わせる],
    ///   引数: [],
    ///   戻り値: 対応していれば`true`
    /// }
    fn is_write_vectored(&self) -> bool {
        self.inner.is_write_vectored()
    }

    /// {
    ///   責務: `poll_flush`: flushを内側のstreamへ委ねる,
    ///   処理: [TCP の flush は待たないため制限を加えない],
    ///   引数: [cx: taskのcontext],
    ///   戻り値: 内側のflush結果
    /// }
    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.inner).poll_flush(cx)
    }

    /// {
    ///   責務: `poll_shutdown`: 送信終了を内側のstreamへ委ねる,
    ///   処理: [TCP の shutdown は待たないため制限を加えない],
    ///   引数: [cx: taskのcontext],
    ///   戻り値: 内側のshutdown結果
    /// }
    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.inner).poll_shutdown(cx)
    }
}

/// {
///   責務: `serve`: 上限付きでHTTP/1接続を受け付ける,
///   処理: [
///     接続を受け付ける。一時的でない受付エラーは1秒待って再試行する,
///     接続枠が無ければ応答せず直ちに閉じる,
///     header受信と書込み停滞の制限時間を付けて接続を処理し、接続終了で枠を返す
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
        let stream = WriteTimeout {
            inner: stream,
            limit: limits.write_timeout,
            stalled: None,
        };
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
    use axum::{body::Body, routing::get};
    use tokio::{
        io::{AsyncReadExt, AsyncWriteExt},
        net::TcpStream,
    };

    use super::*;

    const LARGE_BYTES: usize = 1024 * 1024 * 1024;
    const REQUEST: &[u8] = b"GET / HTTP/1.1\r\nhost: 127.0.0.1\r\n\r\n";

    /// {
    ///   責務: `start`: 指定した上限で試験用サーバを起動する,
    ///   処理: [小さい応答・大きい応答・間隔の空くstream応答の経路を作る, 空きポートへbindし、`serve`をtaskで動かす],
    ///   引数: [limits: 上限値],
    ///   戻り値: 接続先address
    /// }
    async fn start(limits: ServerLimits) -> std::net::SocketAddr {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let router = Router::new()
            .route("/", get(|| async { "ok" }))
            .route(
                "/large",
                get(|| async {
                    let chunks = tokio_stream::iter(
                        (0..1024).map(|_| Ok::<_, io::Error>(vec![0_u8; 1024 * 1024])),
                    );
                    Body::from_stream(chunks)
                }),
            )
            .route(
                "/gaps",
                get(|| async {
                    let gap = Duration::from_millis(500);
                    let chunks = tokio_stream::StreamExt::then(
                        tokio_stream::iter(["first", "second"]),
                        move |chunk| async move {
                            tokio::time::sleep(gap).await;
                            Ok::<_, io::Error>(chunk)
                        },
                    );
                    Body::from_stream(chunks)
                }),
            );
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

    /// {
    ///   責務: `write_timeout_closes_unread_response`: 読まないclientの接続が打ち切られ枠が戻ることを確認する,
    ///   処理: [上限1接続で大きい応答を読まずに放置し、次の接続が通ることと応答が途中で切れることを確認する],
    ///   引数: [],
    ///   戻り値: なし
    /// }
    #[tokio::test]
    async fn write_timeout_closes_unread_response() {
        let address = start(ServerLimits {
            max_connections: 1,
            write_timeout: Duration::from_millis(200),
            ..ServerLimits::default()
        })
        .await;
        let mut stalled = TcpStream::connect(address).await.unwrap();
        stalled
            .write_all(b"GET /large HTTP/1.1\r\nhost: 127.0.0.1\r\n\r\n")
            .await
            .unwrap();
        let mut recovered = 0;
        for _ in 0..200 {
            tokio::time::sleep(Duration::from_millis(50)).await;
            let mut next = TcpStream::connect(address).await.unwrap();
            recovered = exchange(&mut next).await;
            if recovered > 0 {
                break;
            }
        }
        assert!(recovered > 0);
        let mut received = Vec::new();
        let _ = tokio::time::timeout(Duration::from_secs(5), stalled.read_to_end(&mut received))
            .await
            .unwrap();
        assert!(received.len() < LARGE_BYTES);
    }

    /// {
    ///   責務: `write_timeout_keeps_streams_with_gaps`: 送るdataが無い時間は打ち切らないことを確認する,
    ///   処理: [書込み上限より長い間隔で2片を返すstreamが最後まで届くことを確認する],
    ///   引数: [],
    ///   戻り値: なし
    /// }
    #[tokio::test]
    async fn write_timeout_keeps_streams_with_gaps() {
        let address = start(ServerLimits {
            write_timeout: Duration::from_millis(100),
            ..ServerLimits::default()
        })
        .await;
        let mut stream = TcpStream::connect(address).await.unwrap();
        stream
            .write_all(b"GET /gaps HTTP/1.1\r\nhost: 127.0.0.1\r\nconnection: close\r\n\r\n")
            .await
            .unwrap();
        let mut received = Vec::new();
        tokio::time::timeout(Duration::from_secs(5), stream.read_to_end(&mut received))
            .await
            .unwrap()
            .unwrap();
        let text = String::from_utf8(received).unwrap();
        assert!(text.contains("first") && text.contains("second"));
    }
}
