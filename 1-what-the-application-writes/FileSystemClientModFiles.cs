using System.Diagnostics.CodeAnalysis;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;
using System.Xml;
using System.Xml.Linq;
using WotReplayRadar.Domain.Players;
using WotReplayRadar.Library.Adapters.Persistence;
using WotReplayRadar.Library.ClientMod;

namespace WotReplayRadar.Library.Adapters.ClientMod;

/// <summary>
/// The client mod's files in game folders on disk (<c>CLIENT_MOD.md</c>, <c>CLIENT_MOD_FILES.md</c>).
/// </summary>
/// <remarks>
/// <para>
/// A game folder is known by its <c>paths.xml</c>, where the client itself reads which folder of mods it loads and by
/// which mask: <c>./mods/2.4.2.2</c> with <c>*.wotmod</c> for World of Tanks, <c>./mods/1.47.0.0</c> with
/// <c>*.mtmod</c> for «Мир танков». Before <c>.mtmod</c> the clients of both publishers in the realm RU loaded
/// <c>*.wotmod</c>; their servers are gone and nothing in them tells the publisher, so <c>version.xml</c> is asked for
/// the realm and such a client is one too old for the mod.
/// </para>
/// <para>
/// Only two kinds of file are ever written or deleted there: packages named <c>wrr.battle_keeper_&lt;version&gt;</c>
/// that lie in a version's folder of mods itself, and <c>mods/configs/wrr.battle_keeper/settings.json</c>. A file is
/// written beside its place and then renamed, so the game never meets half of one. Whatever a folder holds is
/// untrusted: sizes are limited, and a folder name of <c>paths.xml</c> is taken only when it is one plain name.
/// </para>
/// </remarks>
public sealed partial class FileSystemClientModFiles : IClientModFiles
{
    /// <summary>The name of the folder of the mod's packages, which lies beside the published application.</summary>
    public const string PackagesFolder = "ClientMod";

    private const string PackageId = "wrr.battle_keeper";
    private const string WargamingExtension = ".wotmod";
    private const string LestaExtension = ".mtmod";
    private const int LargestPathsFile = 4 * 1024 * 1024;
    private const int LargestVersionFile = 64 * 1024;
    private const int LargestJsonFile = 256 * 1024;
    private const int SharingViolation = 32;
    private const int LockViolation = 33;

    private readonly string _packages;
    private readonly string _battles;
    private readonly string _answers;
    private readonly Action<Exception> _failed;

    /// <summary>Creates the access to the mod's files.</summary>
    /// <param name="packages">The folder with one package for each game, beside the application.</param>
    /// <param name="battles">The folder of the mod's battles, with one folder in it for each game folder.</param>
    /// <param name="answers">The folder the mod is to write about itself into, one file for each game folder.</param>
    /// <param name="failed">Told of every refusal of the system.</param>
    /// <exception cref="ArgumentException">A folder is null, blank or no valid path.</exception>
    /// <exception cref="ArgumentNullException"><paramref name="failed" /> is null.</exception>
    public FileSystemClientModFiles(string packages, string battles, string answers, Action<Exception> failed)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(packages);
        ArgumentException.ThrowIfNullOrWhiteSpace(battles);
        ArgumentException.ThrowIfNullOrWhiteSpace(answers);
        ArgumentNullException.ThrowIfNull(failed);
        _packages = Path.GetFullPath(packages);
        _battles = Path.GetFullPath(battles);
        _answers = Path.GetFullPath(answers);
        _failed = failed;
    }

    /// <inheritdoc />
    public string BattlesFolderOf(string folder) => Path.Combine(_battles, NameOf(folder));

    /// <inheritdoc />
    public void MakeOwnFolders(string folder)
    {
        try
        {
            Directory.CreateDirectory(BattlesFolderOf(folder));
            Directory.CreateDirectory(_answers);
        }
        catch (Exception error) when (IsRefusal(error))
        {
            _failed(error);
        }
    }

    /// <inheritdoc />
    public GameFolder Read(string folder)
    {
        if (!Directory.Exists(folder))
        {
            return new GameFolder(folder, GameFolderKind.Unreachable);
        }

        try
        {
            if (ReadShared(Path.Combine(folder, "paths.xml"), LargestPathsFile) is not { } content)
            {
                return new GameFolder(folder, GameFolderKind.NoGame);
            }

            var paths = RootOf(content)?.Element("Paths")?.Elements("Path").ToArray();
            if (paths is null or [])
            {
                return new GameFolder(folder, GameFolderKind.NoGame);
            }

            foreach (var path in paths)
            {
                if (ProviderOf(path.Attribute("mask")?.Value) is { } provider
                    && ModsFolder().Match(path.Value.Trim()) is { Success: true } match
                    && match.Groups["version"].Value is var version && IsVersion(version))
                {
                    return provider == GameProvider.Wargaming && IsOfRealmRu(folder)
                        ? new GameFolder(folder, GameFolderKind.GameWithoutMods)
                        : new GameFolder(folder, GameFolderKind.Game, provider, version);
                }
            }

            return new GameFolder(folder, GameFolderKind.GameWithoutMods);
        }
        catch (Exception error) when (error is FileNotFoundException or DirectoryNotFoundException or XmlException)
        {
            return new GameFolder(folder, GameFolderKind.NoGame);
        }
        catch (Exception error) when (IsRefusal(error))
        {
            return new GameFolder(folder, GameFolderKind.Unreachable);
        }
    }

    /// <inheritdoc />
    public ClientModPresence Look(GameFolder game, string version)
    {
        ArgumentNullException.ThrowIfNull(game);
        string[] found = [];
        try
        {
            found =
            [
                .. PackagesIn(game.Path, version)
                    .Where(path => path.EndsWith(ExtensionOf(game.Provider), StringComparison.OrdinalIgnoreCase))
            ];
            return found is []
                ? ClientModPresence.Absent
                : OwnPackage(game.Provider) is { } own && found.Any(path => !Suffices(path, own))
                    ? ClientModPresence.Older
                    : ClientModPresence.Current;
        }
        catch (Exception error) when (IsRefusal(error))
        {
            // A package that another program holds is there, though it cannot be compared now.
            return found is [] ? ClientModPresence.Absent : ClientModPresence.Current;
        }
    }

    /// <inheritdoc />
    public bool HasSettings(string folder)
    {
        try
        {
            return ReadShared(SettingsPath(folder), LargestJsonFile) is { } content
                && JsonSerializer.Deserialize(content, SettingsJson.Default.Settings) == SettingsFor(folder);
        }
        catch (Exception error) when (error is JsonException || IsRefusal(error))
        {
            return false;
        }
    }

    /// <inheritdoc />
    public async Task<ClientModChange> InstallAsync(GameFolder game, CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(game);
        if (game.Kind != GameFolderKind.Game)
        {
            throw new ArgumentException("The folder holds no game that loads mods.", nameof(game));
        }

        try
        {
            var own = OwnPackage(game.Provider)
                ?? throw new FileNotFoundException("The application has no package of the client mod.");
            Directory.CreateDirectory(BattlesFolderOf(game.Path));
            Directory.CreateDirectory(_answers);

            // The settings come first: without a package they do nothing, and a package without them does nothing.
            if (!HasSettings(game.Path))
            {
                await AtomicFile.WriteAsync(
                        SettingsPath(game.Path),
                        (stream, token) => JsonSerializer.SerializeAsync(
                            stream, SettingsFor(game.Path), SettingsJson.Default.Settings, token),
                        cancellationToken)
                    .ConfigureAwait(false);
            }

            // Two packages of one mod must not lie side by side, so the older goes before the new one comes.
            foreach (var path in PackagesIn(game.Path, game.Version).Where(path => !Suffices(path, own)).ToArray())
            {
                File.Delete(path);
            }

            if (!PackagesIn(game.Path, game.Version).Any())
            {
                await using var source = new FileStream(
                    own, FileMode.Open, FileAccess.Read, FileShare.Read, 4096, useAsync: true);
                await AtomicFile.WriteAsync(
                        Path.Combine(ModsPath(game.Path, game.Version), Path.GetFileName(own)),
                        source.CopyToAsync,
                        cancellationToken)
                    .ConfigureAwait(false);
            }

            return ClientModChange.Done;
        }
        catch (Exception error) when (IsRefusal(error))
        {
            return Refusal(error);
        }
    }

    /// <inheritdoc />
    public ClientModChange DeletePackages(string folder, IEnumerable<string> versions)
    {
        ArgumentNullException.ThrowIfNull(versions);
        try
        {
            foreach (var path in versions.SelectMany(version => PackagesIn(folder, version)).ToArray())
            {
                File.Delete(path);
            }

            return ClientModChange.Done;
        }
        catch (Exception error) when (IsRefusal(error))
        {
            return Refusal(error);
        }
    }

    /// <inheritdoc />
    public ClientModChange DeleteSettings(string folder)
    {
        try
        {
            var path = SettingsPath(folder);
            var own = Path.GetDirectoryName(path)!;
            if (!Directory.Exists(own))
            {
                return ClientModChange.Done;
            }

            File.Delete(path);
            if (!Directory.EnumerateFileSystemEntries(own).Any())
            {
                Directory.Delete(own);
            }

            return ClientModChange.Done;
        }
        catch (Exception error) when (IsRefusal(error))
        {
            return Refusal(error);
        }
    }

    /// <inheritdoc />
    public ClientModAnswer? ReadAnswer(string folder)
    {
        try
        {
            return ReadShared(AnswerPath(folder), LargestJsonFile) is { } content
                && JsonSerializer.Deserialize(content, SettingsJson.Default.Status) is
                { Format: 1, StartedAt: { } started } status
                && TryMoment(started, out var startedAt)
                    ? new ClientModAnswer(
                        startedAt.Value,
                        status.Works?.Results ?? false,
                        status.Works?.Replays,
                        TryMoment(status.LastBattle?.StartedAt, out var battle) ? battle : null)
                    : null;
        }
        catch (Exception error) when (error is JsonException || IsRefusal(error))
        {
            // The mod takes the file away for a moment whenever it writes it.
            return null;
        }
    }

    /// <inheritdoc />
    public void ForgetAnswer(string folder) => AtomicFile.TryDelete(AnswerPath(folder));

    /// <summary>Tells whether a text is the plain name of a version's folder, which leads nowhere else.</summary>
    internal static bool IsVersion([NotNullWhen(true)] string? text) =>
        text is not null && VersionFolder().IsMatch(text);

    [GeneratedRegex(@"^(\./)?mods/(?<version>[^/]+)/?$", RegexOptions.CultureInvariant)]
    private static partial Regex ModsFolder();

    [GeneratedRegex(@"^[0-9][0-9A-Za-z._ -]*[0-9A-Za-z]\z", RegexOptions.CultureInvariant)]
    private static partial Regex VersionFolder();

    [GeneratedRegex(
        @"^wrr\.battle_keeper_(?<version>[0-9]+(\.[0-9]+){1,3})\.(wotmod|mtmod)$",
        RegexOptions.CultureInvariant | RegexOptions.IgnoreCase)]
    private static partial Regex PackageName();

    private static GameProvider? ProviderOf(string? mask) => mask switch
    {
        "*" + WargamingExtension => GameProvider.Wargaming,
        "*" + LestaExtension => GameProvider.Lesta,
        _ => null
    };

    private static string ExtensionOf(GameProvider provider) =>
        provider == GameProvider.Lesta ? LestaExtension : WargamingExtension;

    private static string ModsPath(string folder, string version) => Path.Combine(folder, "mods", version);

    private static string SettingsPath(string folder) =>
        Path.Combine(folder, "mods", "configs", PackageId, "settings.json");

    private static Version VersionOf(string package) =>
        Version.TryParse(PackageName().Match(Path.GetFileName(package)).Groups["version"].Value, out var version)
            ? version
            : new Version(0, 0);

    private static IEnumerable<string> PackagesIn(string folder, string version)
    {
        var mods = ModsPath(folder, version);
        return Directory.Exists(mods)
            ? Directory.EnumerateFiles(mods).Where(path => PackageName().IsMatch(Path.GetFileName(path)))
            : [];
    }

    // A package of a newer application stays; one of the same version must have the same bytes.
    private static bool Suffices(string path, string own) => VersionOf(path).CompareTo(VersionOf(own)) switch
    {
        > 0 => string.Equals(Path.GetExtension(path), Path.GetExtension(own), StringComparison.OrdinalIgnoreCase),
        0 => string.Equals(Path.GetFileName(path), Path.GetFileName(own), StringComparison.OrdinalIgnoreCase)
            && new FileInfo(path).Length == new FileInfo(own).Length
            && File.ReadAllBytes(path).AsSpan().SequenceEqual(File.ReadAllBytes(own)),
        _ => false
    };

    private static byte[]? ReadShared(string path, int largest)
    {
        if (!File.Exists(path))
        {
            return null;
        }

        // Shared for deletion too, since the mod replaces its file while the application may be reading it.
        using var stream = new FileStream(
            path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        if (stream.Length > largest)
        {
            return null;
        }

        var content = new byte[stream.Length];
        stream.ReadExactly(content);
        return content;
    }

    private static XElement? RootOf(byte[] content)
    {
        using var reader = XmlReader.Create(
            new MemoryStream(content), new XmlReaderSettings { DtdProcessing = DtdProcessing.Prohibit });
        return XDocument.Load(reader).Root;
    }

    // A version file that is absent or cannot be read says nothing, and the mask of the packages decides alone.
    private static bool IsOfRealmRu(string folder)
    {
        try
        {
            return ReadShared(Path.Combine(folder, "version.xml"), LargestVersionFile) is { } content
                && RootOf(content)?.Element("meta")?.Element("realm")?.Value.Trim() == "RU";
        }
        catch (Exception error) when (error is XmlException || IsRefusal(error))
        {
            return false;
        }
    }

    private static bool TryMoment(long? seconds, [NotNullWhen(true)] out DateTimeOffset? moment)
    {
        moment = seconds is { } known and > 0 and < 253_402_300_800
            ? DateTimeOffset.FromUnixTimeSeconds(known)
            : null;
        return moment is not null;
    }

    private static bool IsRefusal(Exception error) => error is IOException or UnauthorizedAccessException;

    private ClientModChange Refusal(Exception error)
    {
        if (error is IOException && (error.HResult & 0xFFFF) is SharingViolation or LockViolation
            && OperatingSystem.IsWindows())
        {
            return ClientModChange.InUse;
        }

        _failed(error);
        return ClientModChange.Refused;
    }

    private string? OwnPackage(GameProvider provider) => Directory.Exists(_packages)
        ? Directory.EnumerateFiles(_packages, "*" + ExtensionOf(provider))
            .Where(path => PackageName().IsMatch(Path.GetFileName(path)))
            .MaxBy(VersionOf)
        : null;

    private string AnswerPath(string folder) => Path.Combine(_answers, NameOf(folder) + ".json");

    // A short name for each game folder, the same at every install, that tells nothing of the path.
    private static string NameOf(string folder)
    {
        var path = OperatingSystem.IsWindows() ? folder.ToUpperInvariant() : folder;
        return Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(path)).AsSpan(0, 8));
    }

    private Settings SettingsFor(string folder) => new(BattlesFolderOf(folder), AnswerPath(folder));

    private sealed record Settings(string? Battles, string? Status);

    private sealed record Status(int? Format, long? StartedAt, Works? Works, LastBattle? LastBattle);

    private sealed record Works(bool? Results, bool? Replays);

    private sealed record LastBattle(long? StartedAt);

    [JsonSourceGenerationOptions(PropertyNamingPolicy = JsonKnownNamingPolicy.CamelCase, WriteIndented = true)]
    [JsonSerializable(typeof(Settings))]
    [JsonSerializable(typeof(Status))]
    private sealed partial class SettingsJson : JsonSerializerContext;
}
