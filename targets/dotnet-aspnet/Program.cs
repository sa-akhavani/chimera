// dotnet-aspnet target: Kestrel's MultipartReader.
//
// The only .NET slot, and it earns it: Kestrel's HTTP/1.1 parser and
// MultipartReader are an independent implementation lineage from everything
// else on the fleet, written to be strict where most of the others are lenient.

using System.Text;
using System.Text.Json;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.WebUtilities;
using Microsoft.AspNetCore.Server.Kestrel.Core;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using Microsoft.Net.Http.Headers;

const string Target = "dotnet-aspnet";
const int MaxValue = 4096;

var builder = WebApplication.CreateBuilder(args);
builder.Logging.ClearProviders();

builder.WebHost.ConfigureKestrel(options =>
{
    options.ListenAnyIP(int.TryParse(Environment.GetEnvironmentVariable("PORT"), out var p) ? p : 8080);
    options.Limits.MaxRequestBodySize = 16 * 1024 * 1024;
    // The fuzzer mutates the request line and headers. Kestrel must pass them
    // to the app rather than 400 at the HTTP layer, or every mutation that
    // touches the head reads as reject_server and the body parser is never
    // exercised.
    options.AllowSynchronousIO = true;
});

var app = builder.Build();

app.Run(async context =>
{
    var fields = new List<Dictionary<string, object?>>();
    string? parseError = null;
    long bodyLen = 0;

    string? contentType = context.Request.ContentType;
    var lowered = contentType?.ToLowerInvariant() ?? string.Empty;

    try
    {
        if (lowered.Contains("multipart/"))
        {
            // MultipartReader directly, not Request.ReadFormAsync: the reader
            // preserves section order, and the form collection is a dictionary.
            var boundary = HeaderUtilities
                .RemoveQuotes(MediaTypeHeaderValue.Parse(contentType!).Boundary)
                .Value;

            if (string.IsNullOrEmpty(boundary))
            {
                parseError = "no boundary parameter in Content-Type";
            }
            else
            {
                var reader = new MultipartReader(boundary, context.Request.Body)
                {
                    // Generous on purpose: a limit must never be what decides
                    // whether this parser accepts an input.
                    BodyLengthLimit = 16 * 1024 * 1024,
                    HeadersLengthLimit = 65536,
                };
                MultipartSection? section;
                while ((section = await reader.ReadNextSectionAsync()) != null)
                {
                    var hasDisposition = ContentDispositionHeaderValue.TryParse(
                        section.ContentDisposition, out var disposition);

                    string name = hasDisposition
                        ? HeaderUtilities.RemoveQuotes(disposition!.Name).Value ?? string.Empty
                        : string.Empty;
                    string? filename = hasDisposition && disposition!.FileName.HasValue
                        ? HeaderUtilities.RemoveQuotes(disposition.FileName).Value
                        : null;

                    using var ms = new MemoryStream();
                    await section.Body.CopyToAsync(ms);
                    var bytes = ms.ToArray();
                    bodyLen += bytes.Length;

                    fields.Add(MkField(
                        name,
                        Latin1(bytes),
                        filename is null ? "text" : "file",
                        filename));
                }
            }
        }
        else
        {
            using var ms = new MemoryStream();
            await context.Request.Body.CopyToAsync(ms);
            var raw = ms.ToArray();
            bodyLen = raw.Length;

            if (lowered.Contains("urlencoded"))
            {
                // Split then decode per pair, preserving emission order.
                foreach (var pair in Latin1(raw).Split('&'))
                {
                    if (pair.Length == 0) continue;
                    var idx = pair.IndexOf('=');
                    var rawName = idx < 0 ? pair : pair[..idx];
                    var rawVal = idx < 0 ? string.Empty : pair[(idx + 1)..];
                    try
                    {
                        fields.Add(MkField(
                            Uri.UnescapeDataString(rawName.Replace("+", " ")),
                            Uri.UnescapeDataString(rawVal.Replace("+", " ")),
                            "text",
                            null));
                    }
                    catch (Exception ex)
                    {
                        parseError ??= Truncate($"{ex.GetType().Name}: {ex.Message}");
                    }
                }
            }
        }
    }
    catch (Exception ex)
    {
        parseError = Truncate($"{ex.GetType().Name}: {ex.Message}");
    }

    var doc = new Dictionary<string, object?>
    {
        ["target"] = Target,
        ["lang"] = "dotnet",
        ["framework"] = "aspnetcore",
        ["framework_version"] = Environment.Version.ToString(),
        ["parser"] = "kestrel-MultipartReader",
        ["request_id"] = context.Request.Headers["X-Chimera-Id"].ToString(),
        ["method"] = context.Request.Method,
        ["path"] = context.Request.Path.ToString(),
        ["content_type"] = contentType,
        ["body_len"] = bodyLen,
        ["fields"] = fields,
        ["parse_error"] = parseError,
    };

    context.Response.StatusCode = 200;
    context.Response.ContentType = "application/json";
    // JavaScriptEncoder default escapes non-ASCII, which is what the transport
    // expects: a parsed control byte must not appear raw in the JSON.
    await context.Response.WriteAsync(JsonSerializer.Serialize(doc));
});

app.Run();

static Dictionary<string, object?> MkField(string name, string value, string kind, string? filename)
{
    var truncated = value.Length > MaxValue;
    return new Dictionary<string, object?>
    {
        ["name"] = name,
        ["value"] = truncated ? value[..MaxValue] : value,
        ["kind"] = kind,
        ["filename"] = filename,
        ["value_truncated"] = truncated,
    };
}

// One byte -> one char, so bytes a parser emitted are reported as emitted.
static string Latin1(byte[] bytes) => Encoding.Latin1.GetString(bytes);

static string Truncate(string s) => s.Length > 400 ? s[..400] : s;
