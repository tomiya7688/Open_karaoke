using Avalonia;
using Avalonia.Controls;
using Avalonia.Headless;
using Avalonia.Media;
using Avalonia.Threading;
using OpenKaraoke.Client;
using OpenKaraoke.Gui;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [PitchBarViewTests: 幅0以下のPitchBarViewの描画が例外を出さず、歌唱線の座標が有限であることを確かめる]
///   フィールド: []
/// }
internal static class PitchBarViewTests
{
    /// {
    ///   責務: [ZeroWidth: 幅0のPitchBarViewに線とバーを設定して描画しても例外が出ず、線の座標が有限であることを確かめる]
    ///   処理: [
    ///     1: ヘッドレス描画を起動する,
    ///     2: 幅0・高さ40のPitchBarViewに音程バー・歌唱線・現在位置を設定し、ウィンドウに載せて描画する,
    ///     3: 描画後も例外が出ず、Boundsの幅が0であることを確かめる,
    ///     4: 歌唱線の各点を幅0で写した横位置と縦位置が有限であることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: [完了したTask]
    /// }
    internal static Task ZeroWidth()
    {
        // ヘッドレスUIの同期文脈を他のテストへ残さないよう、専用のスレッドで実行する。
        Exception? failure = null;
        var thread = new Thread(() =>
        {
            try { RunZeroWidth(); }
            catch (Exception error) { failure = error; }
        });
        thread.Start();
        thread.Join();
        if (failure is not null) throw new InvalidOperationException("Zero-width PitchBarView check failed.", failure);
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [RunZeroWidth: 専用スレッドでヘッドレス描画を起動し、幅0のPitchBarViewを描いて確かめる]
    ///   処理: [1: ヘッドレス描画を起動する, 2: 幅0のビューを描画する, 3: 例外・Bounds・座標を確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    private static void RunZeroWidth()
    {
        AppBuilder.Configure<Application>()
            .UseSkia()
            .UseHeadless(new AvaloniaHeadlessPlatformOptions { UseHeadlessDrawing = false })
            .SetupWithoutStarting();
        var line = new[] { new PitchLinePoint(0.1, 0.2), new PitchLinePoint(0.5, 0.6), new PitchLinePoint(0.9, 1.0) };
        var view = new PitchBarView
        {
            Width = 0,
            Height = 40,
            HorizontalAlignment = Avalonia.Layout.HorizontalAlignment.Left,
            Bars = [new PitchBar(0.1, 0.2, 0.3, 0.4, 60, true)],
            PitchLines = [line],
            PitchLineBrush = Brushes.Red,
            PlayheadX = 0.5,
            PlayheadBrush = Brushes.Blue,
            BarBrush = Brushes.Gray,
            ActiveBrush = Brushes.Green,
            TrackBrush = Brushes.Black,
        };
        var window = new Window { Width = 200, Height = 100, Content = view };
        window.Show();
        Dispatcher.UIThread.RunJobs();
        AvaloniaHeadlessPlatform.ForceRenderTimerTick();
        using var frame = window.CaptureRenderedFrame();
        Check(frame is not null, "The zero-width view should still produce a frame.");
        Check(view.Bounds.Width <= 0, "The view should have zero width.");
        foreach (var point in line)
        {
            var x = point.X * view.Bounds.Width;
            var y = view.Bounds.Height * (1 - point.Y);
            Check(double.IsFinite(x) && double.IsFinite(y), "Pitch line coordinates at zero width should be finite.");
        }
        window.Close();
    }
}
