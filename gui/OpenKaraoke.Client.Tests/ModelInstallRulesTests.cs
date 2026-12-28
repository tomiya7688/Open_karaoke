using System.IO;
using System.Text.Json;
using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [ModelInstallRulesTests: モデル導入のREST要求の組み立てと応答の解釈が、契約どおりに通り・拒否されることを検証する]
///   フィールド: []
///   補足: [通信は使わない。値だけで結果が決まる純粋な関数を確かめる]
/// }
internal static class ModelInstallRulesTests
{
    private const string Hash = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    /// {
    ///   責務: [Manifest: 試験用の正しい導入用manifestを作る]
    ///   引数: [files: ファイル一覧(省略時は1件)]
    ///   戻り値: [導入用manifest]
    /// }
    private static ModelInstallManifest Manifest(params ModelInstallFile[] files) =>
        new(1, "demo-model", "Demo", "pitch", "demo_backend", "1.0.0",
            files.Length > 0 ? files : [new ModelInstallFile("weights.bin", "https://example.com/weights.bin", Hash, 1024)]);

    /// {
    ///   責務: [Rejects: 処理が指定の例外を投げることを確かめる(同期版)]
    ///   引数: [action: 試す処理]
    ///   戻り値: [指定の例外が出ればtrue]
    /// }
    private static bool Rejects<T>(Action action) where T : Exception
    {
        try
        {
            action();
            return false;
        }
        catch (T)
        {
            return true;
        }
    }

    /// {
    ///   責務: [Paths: 導入の相対パスとIDの形式検査を確かめる]
    ///   処理: [1: 開始パスと状態パスを作る, 2: 不正なIDを拒否する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static void Paths()
    {
        Check(ModelInstallRules.InstallsPath == "model-installs", "Unexpected install path.");
        Check(ModelInstallRules.StatusPath("demo-model.v2") == "model-installs/demo-model.v2", "Unexpected status path.");
        foreach (var id in new[] { "", "../x", "a/b", "A", "a?x=1", "-a", "a\n", new string('a', 65) })
            Check(Rejects<ArgumentException>(() => ModelInstallRules.StatusPath(id)), $"ID was accepted: {id}");
    }

    /// {
    ///   責務: [Body: 導入開始の本文がsnake_caseで、null・契約外の値を含まず、不正な項目を拒否することを確かめる]
    ///   処理: [
    ///     1: 正しいmanifestの本文を読み、項目名と値を確かめる,
    ///     2: 不正なファイル名・URL・SHA-256・サイズ・重複・manifest.jsonを拒否する,
    ///     3: 上限を超える本文を拒否する
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static void Body()
    {
        using var doc = JsonDocument.Parse(ModelInstallRules.InstallBody(Manifest()));
        var root = doc.RootElement;
        Check(root.GetProperty("manifest_version").GetInt32() == 1 && root.GetProperty("id").GetString() == "demo-model" &&
            root.GetProperty("backend").GetString() == "demo_backend", "Manifest fields were not serialized in snake_case.");
        Check(root.EnumerateObject().Select(p => p.Name).SequenceEqual(["manifest_version", "id", "name", "role", "backend", "version", "files"]),
            "Unexpected or null fields were sent.");
        var file = root.GetProperty("files")[0];
        Check(file.GetProperty("sha256").GetString() == Hash && file.GetProperty("size").GetInt64() == 1024 &&
            file.EnumerateObject().Select(p => p.Name).SequenceEqual(["name", "url", "sha256", "size"]), "File fields were wrong.");

        var good = new ModelInstallFile("weights.bin", "https://example.com/weights.bin", Hash, 1024);
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good with { Name = "manifest.json" }))), "manifest.json was accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good with { Name = "CON.txt" }))), "Device name was accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good with { Name = "../x" }))), "Path name was accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good with { Url = "http://example.com/a" }))), "http URL was accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good with { Url = "https://user:pw@example.com/a" }))), "URL credentials were accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good with { Sha256 = Hash.ToUpperInvariant() }))), "Upper-case SHA-256 was accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good with { Size = 0 }))), "Zero size was accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good, good with { Name = "WEIGHTS.bin" }))), "Duplicate names were accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(new ModelInstallManifest(1, "demo-model", "Demo", "pitch", "demo_backend", "1.0.0", []))),
            "An empty file list was accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest() with { Id = "Bad Id" })), "Invalid ID was accepted.");
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest() with { ManifestVersion = 2 })), "Unknown manifest version was accepted.");

        var many = Enumerable.Range(0, 64).Select(i => good with { Name = $"part{i:D3}.bin", Size = 1 }).ToArray();
        var large = Manifest(many) with { Name = new string('n', 128) };
        Check(ModelInstallRules.InstallBody(large).Length < ModelInstallRules.MaxManifestBytes, "Within-limit body was rejected.");
        var longUrl = "https://example.com/" + new string('a', 2100);
        Check(Rejects<ArgumentException>(() => ModelInstallRules.InstallBody(Manifest(good with { Url = longUrl }))), "Over-long URL was accepted.");
    }

    /// {
    ///   責務: [ParseStart: 開始応答が同じIDで状態installingの時だけ通ることを確かめる]
    ///   処理: [1: 正しい応答を読む, 2: 別のID・他の状態・形式不正・nullを拒否する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static void ParseStart()
    {
        var start = ModelInstallRules.ParseStart("""{"id":"demo-model","state":"installing"}""", "demo-model");
        Check(start.Id == "demo-model" && start.State == "installing", "Start response was not parsed.");
        Check(Rejects<InvalidDataException>(() => ModelInstallRules.ParseStart("""{"id":"other","state":"installing"}""", "demo-model")), "Another ID was accepted.");
        Check(Rejects<InvalidDataException>(() => ModelInstallRules.ParseStart("""{"id":"demo-model","state":"failed"}""", "demo-model")), "Non-start state was accepted.");
        Check(Rejects<InvalidDataException>(() => ModelInstallRules.ParseStart("{not json", "demo-model")), "Broken JSON was accepted.");
        Check(Rejects<InvalidDataException>(() => ModelInstallRules.ParseStart("null", "demo-model")), "Null body was accepted.");
    }

    /// {
    ///   責務: [ParseStatus: 状態応答の既知の7状態を通し、未知の状態・別のIDを拒否し、失敗の理由を残すことを確かめる]
    ///   処理: [1: 7つの既知の状態を通す, 2: 失敗の理由を読む, 3: 未知の状態・別のID・形式不正を拒否する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static void ParseStatus()
    {
        foreach (var state in new[] { "installing", "installed", "not_installed", "corrupt", "unmanaged", "failed", "cancelled" })
        {
            var status = ModelInstallRules.ParseStatus($$"""{"id":"demo-model","state":"{{state}}"}""", "demo-model");
            Check(status.State == state && status.Error is null, $"State {state} was not accepted.");
        }
        var failed = ModelInstallRules.ParseStatus("""{"id":"demo-model","state":"failed","error":"hash_mismatch"}""", "demo-model");
        Check(failed.Error == "hash_mismatch", "Failure reason was not kept.");
        Check(Rejects<InvalidDataException>(() => ModelInstallRules.ParseStatus("""{"id":"demo-model","state":"done"}""", "demo-model")), "Unknown state was accepted.");
        Check(Rejects<InvalidDataException>(() => ModelInstallRules.ParseStatus("""{"id":"other","state":"installed"}""", "demo-model")), "Another ID was accepted.");
        Check(Rejects<InvalidDataException>(() => ModelInstallRules.ParseStatus("[]", "demo-model")), "Array body was accepted.");
    }
}
