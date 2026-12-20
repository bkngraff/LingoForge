using System.Text;
using System.Text.Json;
using UAssetAPI;
using UAssetAPI.ExportTypes;
using UAssetAPI.PropertyTypes.Objects;
using UAssetAPI.PropertyTypes.Structs;
using UAssetAPI.UnrealTypes;
using UAssetAPI.UnrealTypes.EngineEnums;

try
{
    if (args.Length > 1 && args[0] == "catalog")
    {
        foreach (var path in args.Skip(1))
        {
            try
            {
                var asset = new UAsset(path, EngineVersion.VER_UE4_27);
                var entries = Catalog(asset).ToArray();
                Console.WriteLine(JsonSerializer.Serialize(new { Path = path, Entries = entries }));
            }
            catch (Exception exception)
            {
                Console.WriteLine(JsonSerializer.Serialize(new { Path = path, Error = exception.GetType().Name }));
            }
        }
        return 0;
    }

    if (args.Length == 2 && args[0] == "inspect")
    {
        var asset = new UAsset(args[1], EngineVersion.VER_UE4_27);
        Console.Write(JsonSerializer.Serialize(ReadTextEntries(asset)));
        return 0;
    }

    if (args.Length == 5 && args[0] == "edit")
    {
        var asset = new UAsset(args[1], EngineVersion.VER_UE4_27);
        var entries = ReadTextEntries(asset);
        var matches = entries.Where(entry => entry.Key == args[2]).ToArray();
        if (matches.Length != 1)
            throw new InvalidDataException($"Expected one FText with key {args[2]}, found {matches.Length}.");
        if (matches[0].Text != args[3])
            throw new InvalidDataException("The source text does not match the selected CSV row.");

        var target = FindTextProperties(asset).Single(property => property.Value?.ToString() == args[2]);
        target.CultureInvariantString = new FString(args[4]);
        asset.Write(out var uassetStream, out var uexpStream);
        WriteBinaryResult(uassetStream, uexpStream);
        return 0;
    }

    Console.Error.WriteLine("Usage: UAssetBridge inspect <asset.uasset> | edit <asset.uasset> <key> <source> <translation>");
    return 2;
}
catch (Exception exception)
{
    Console.Error.WriteLine(exception.Message);
    return 1;
}

static List<TextEntry> ReadTextEntries(UAsset asset)
{
    return FindTextProperties(asset)
        .Select(property => new TextEntry(property.Value?.ToString() ?? "", property.CultureInvariantString?.ToString() ?? ""))
        .Where(entry => !string.IsNullOrEmpty(entry.Key))
        .ToList();
}

static IEnumerable<TextPropertyData> FindTextProperties(UAsset asset) =>
    TextProperties(asset).Select(entry => entry.Property);

static IEnumerable<CatalogEntry> Catalog(UAsset asset)
{
    foreach (var (location, property) in TextProperties(asset))
    {
        if (property.HistoryType != TextHistoryType.Base) continue;
        var key = property.Value?.ToString();
        var source = property.CultureInvariantString?.ToString();
        if (!string.IsNullOrWhiteSpace(key) && !string.IsNullOrWhiteSpace(source) && source.Any(char.IsLetter))
            yield return new CatalogEntry(location, property.Namespace?.ToString() ?? "", key, source);
    }
}

static IEnumerable<(string Location, TextPropertyData Property)> TextProperties(UAsset asset)
{
    for (int index = 0; index < asset.Exports.Count; index++)
    {
        if (asset.Exports[index] is NormalExport export)
            foreach (var entry in Walk(export.Data, $"$[{index}].Properties"))
                yield return entry;
        if (asset.Exports[index] is DataTableExport table && table.Table?.Data != null)
            foreach (var entry in Walk(table.Table.Data, $"$[{index}].Rows", arrayItems: true))
                yield return entry;
    }
}

static IEnumerable<(string Location, TextPropertyData Property)> Walk(
    IEnumerable<PropertyData> properties, string parent, bool arrayItems = false)
{
    int index = 0;
    foreach (var property in properties)
    {
        var path = arrayItems ? $"{parent}[{index}]" : $"{parent}.{property.Name}";
        index++;
        if (property is TextPropertyData text)
        {
            yield return (path, text);
        }
        else if (property is StructPropertyData structure)
        {
            foreach (var nested in Walk(structure.Value, path)) yield return nested;
        }
        else if (property is ArrayPropertyData array)
        {
            foreach (var nested in Walk(array.Value, path, arrayItems: true)) yield return nested;
        }
        else if (property is MapPropertyData map && map.Value != null)
        {
            int pairIndex = 0;
            foreach (var pair in map.Value)
            {
                foreach (var nested in Walk(new[] { pair.Key, pair.Value }, $"{path}[{pairIndex}]", arrayItems: true))
                    yield return nested;
                pairIndex++;
            }
        }
    }
}

static void WriteBinaryResult(MemoryStream uassetStream, MemoryStream uexpStream)
{
    using var writer = new BinaryWriter(Console.OpenStandardOutput(), Encoding.UTF8, leaveOpen: true);
    writer.Write(Encoding.ASCII.GetBytes("LFGASSET"));
    WriteStream(writer, uassetStream);
    WriteStream(writer, uexpStream);
    writer.Flush();
}

static void WriteStream(BinaryWriter writer, MemoryStream stream)
{
    writer.Write(checked((uint)stream.Length));
    stream.Position = 0;
    stream.CopyTo(writer.BaseStream);
}

sealed record TextEntry(string Key, string Text);
sealed record CatalogEntry(string Location, string Namespace, string Key, string Source);
