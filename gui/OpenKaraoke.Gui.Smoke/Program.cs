using System.Diagnostics;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Headless;
using Avalonia.Input;
using Avalonia.Interactivity;
using Avalonia.Threading;
using Avalonia.VisualTree;
using OpenKaraoke.Client;
using OpenKaraoke.Gui;

namespace OpenKaraoke.Gui.Smoke;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length != 3)
        {
            Console.Error.WriteLine("Pass output directory, absolute Core path and absolute Python path.");
            return 2;
        }
        var output = Path.GetFullPath(args[0]);
        var root = Path.Combine(Path.GetTempPath(), "open-karaoke-ui-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(output);
        Directory.CreateDirectory(root);
        MainWindow? window = null;
        try
        {
            AppBuilder.Configure<App>()
                .UseSkia()
                .UseHeadless(new AvaloniaHeadlessPlatformOptions { UseHeadlessDrawing = false })
                .SetupWithoutStarting();
            Check(SynchronizationContext.Current is AvaloniaSynchronizationContext, "Missing UI synchronization context.");
            window = new MainWindow();
            window.Show();
            Flush();
            var model = (ShellViewModel)(window.DataContext ?? throw new InvalidOperationException("Missing ViewModel."));
            var connect = Button(window, "Coreに接続");
            var start = Button(window, "接続テストJobを開始");
            var cancel = Button(window, "キャンセル");
            Check(connect.IsEnabled && !start.IsEnabled && !cancel.IsEnabled, "Initial button bindings failed.");
            Save(window, output, "01-initial.png");

            var tabs = window.GetVisualDescendants().OfType<TabControl>().Single();
            tabs.SelectedIndex = 2;
            Flush();
            var textBoxes = window.GetVisualDescendants().OfType<TextBox>().Where(box => box.IsVisible).ToArray();
            Check(textBoxes.Length == 3, "Settings navigation failed.");
            var nonexistent = Path.Combine(root, "missing-core");
            textBoxes[0].Text = nonexistent;
            Flush();
            Check(model.CoreExecutable == nonexistent, "Settings two-way binding failed.");
            Click(connect);
            PumpUntil(() => model.CanConnect && model.Error.Length > 0, "Missing executable error");
            Check(!model.CanRun, "Failed startup enabled job execution.");
            window.Width = 780;
            window.Height = 580;
            Save(window, output, "02-settings-error-compact.png");

            model.CoreExecutable = Path.GetFullPath(args[1]);
            model.PythonExecutable = Path.GetFullPath(args[2]);
            model.DataDirectory = Path.Combine(root, "data");
            tabs.SelectedIndex = 0;
            window.Width = 1024;
            window.Height = 720;
            Flush();
            Click(connect);
            PumpUntil(() => model.CanRun || (model.CanConnect && model.Error.Length > 0), "Real Core startup");
            Check(model.CanRun && model.Error.Length == 0, "Real GUI connection failed: " + model.Error);
            Check(start.IsEnabled && !connect.IsEnabled, "Connected button bindings failed.");
            Save(window, output, "03-connected.png");

            // 曲タブ: 実Coreの空の曲一覧を読み、検証済みの曲データで歌詞と音程バーの描画を確かめる。
            tabs.SelectedIndex = 1;
            Flush();
            Click(Button(window, "曲一覧を更新"));
            PumpUntil(() => model.CanRefreshSongs || model.Error.Length > 0, "Song list");
            Check(model.Error.Length == 0 && model.SongLibraryStatus == "取り込み済みの曲がありません",
                "Empty song library was not shown: " + model.Error);
            model.Karaoke.Load(new SongTimeline(SmokeSong()));
            model.Karaoke.PositionSeconds = 3.5;
            Flush();
            var bars = window.GetVisualDescendants().OfType<PitchBarView>().Single();
            Check(bars.IsVisible && bars.Bounds.Height >= 160 && bars.Bars?.Count(bar => bar.IsActive) == 1,
                "Pitch bars were not bound to the song position.");
            Check(window.GetVisualDescendants().OfType<TextBlock>().Any(text => text.Text == "二行目"),
                "Current lyric was not rendered.");
            // 結果画面: 歌唱セッションが無く曲が終わっていない間は、表示内容も見出しも出さない。
            Check(!model.ResultScreen.Visible && window.GetVisualDescendants().OfType<TextBlock>().All(text => text.Text != "曲が終わりました"),
                "Result screen was visible before the song finished.");
            // キーボード操作: Core のセッションが無い間の右キーは、位置を変えず「今は操作できません」と知らせる。
            // Core 経由で5秒進むことは単体試験(PlaybackFollowerTests の KeySeek)で確かめる。
            // 曲のセッションを作るには取り込み済みの曲が要るため、この smoke では作らない。
            var beforeKey = model.Karaoke.PositionSamples;
            var rightKey = new KeyEventArgs { RoutedEvent = InputElement.KeyDownEvent, Key = Key.Right, Source = window };
            window.RaiseEvent(rightKey);
            PumpUntil(() => model.Playback.Notice.Length > 0 || model.Error.Length > 0, "Right key refusal");
            Flush();
            Check(model.Karaoke.PositionSamples == beforeKey && model.Playback.Notice == "今は操作できません",
                $"Right key without a Core session was not refused. before={beforeKey} after={model.Karaoke.PositionSamples} notice={model.Playback.Notice}");
            Save(window, output, "03b-song-view.png");
            tabs.SelectedIndex = 0;
            Flush();

            Click(start);
            PumpUntil(() => model.CurrentJob is { Status: "running", Progress: > 0 } || model.Error.Length > 0, "Running job");
            Check(model.CurrentJob?.Status == "running" && cancel.IsEnabled, "Progress/cancel bindings failed.");
            Check(window.GetVisualDescendants().OfType<ProgressBar>().Single().Value > 0, "Progress was not bound to the bar.");
            Save(window, output, "04-running.png");
            PumpUntil(() => model.CurrentJob?.IsTerminal == true || model.Error.Length > 0, "Completed job");
            Check(model.CurrentJob?.Status == "completed" && model.Progress == 100, "GUI did not show completion: " + model.Error);
            Save(window, output, "05-completed.png");

            PumpUntil(() => start.IsEnabled, "Re-enable start");
            Click(start);
            PumpUntil(() => cancel.IsEnabled, "Cancelable job");
            Click(cancel);
            PumpUntil(() => model.CurrentJob?.IsTerminal == true || model.Error.Length > 0, "Cancelled job");
            Check(model.CurrentJob?.Status == "cancelled", "GUI cancellation did not reach the worker.");
            Save(window, output, "06-cancelled.png");
            // Closing while a disconnect is already awaiting process shutdown
            // must wait for that same shutdown, not exit the UI prematurely.
            var shutdown = model.DisconnectAsync();
            window.Close();
            PumpUntil(() => !window.IsVisible, "Owned Core shutdown");
            Check(shutdown.IsCompletedSuccessfully, "Window closed before its in-flight Core shutdown completed.");
            var runtime = Path.Combine(root, "data", "artifacts", ".runtime");
            Check(!Directory.Exists(runtime) || !Directory.EnumerateFileSystemEntries(runtime).Any(), "GUI close left a worker runtime.");
            Console.WriteLine("PASS: actual XAML, settings/error, authenticated Core connection, job progress/completion/cancellation, shutdown race, song lyric/pitch view and seven rendered frames.");
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error);
            return 1;
        }
        finally
        {
            if (window?.IsVisible == true)
            {
                window.Close();
                PumpUntil(() => !window.IsVisible, "Cleanup");
            }
            Directory.Delete(root, recursive: true);
        }
    }

    /// {
    ///   責務: [SmokeSong: 描画確認用の短い曲データを作る]
    ///   処理: [1: 10秒の曲に歌詞2行とノート3つを置く]
    ///   引数: []
    ///   戻り値: [曲データ]
    /// }
    private static SongBundle SmokeSong()
    {
        const ulong second = SongTimeline.SampleRate;
        return new SongBundle(
            new SongManifest(1, Guid.NewGuid().ToString("D"), "スモーク確認用の曲", "Open Karaoke", SongTimeline.SampleRate, 10 * second),
            new LyricsDocument([new("a", "一行目", second, 3 * second), new("b", "二行目", 3 * second, 6 * second)]),
            new NotesDocument([
                new("n1", second, 2 * second, 60, "a"),
                new("n2", 3 * second, 4 * second, 64, "b"),
                new("n3", 4 * second, 5 * second, 67, "b"),
            ]));
    }

    private static Button Button(Window window, string content) => window.GetVisualDescendants()
        .OfType<Button>().Single(button => Equals(button.Content, content));

    private static void Click(Button button)
    {
        Check(button.IsEnabled, "Cannot click a disabled control.");
        button.RaiseEvent(new RoutedEventArgs(Avalonia.Controls.Button.ClickEvent));
        Flush();
    }

    private static void Flush()
    {
        Dispatcher.UIThread.RunJobs();
        AvaloniaHeadlessPlatform.ForceRenderTimerTick();
    }

    private static void PumpUntil(Func<bool> ready, string stage)
    {
        var deadline = Stopwatch.StartNew();
        while (!ready())
        {
            Flush();
            if (deadline.Elapsed > TimeSpan.FromSeconds(60)) throw new TimeoutException(stage);
            Thread.Sleep(10);
        }
        Flush();
    }

    private static void Save(Window window, string output, string name)
    {
        Flush();
        using var frame = window.CaptureRenderedFrame() ?? throw new InvalidOperationException("No rendered frame.");
        Check(frame.PixelSize.Width >= 780 && frame.PixelSize.Height >= 580, "Unexpected rendered dimensions.");
        frame.Save(Path.Combine(output, name));
    }

    private static void Check(bool value, string reason)
    {
        if (!value) throw new InvalidOperationException(reason);
    }
}
