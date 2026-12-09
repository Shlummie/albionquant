using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace AlbionMultiboxer
{
    public enum SiphonedState
    {
        NotRunning,
        Ready,
        Error,
    }

    /// <summary>One Black Market trade from <c>/api/bm/state</c>.</summary>
    public sealed class BmOpportunity
    {
        public string Name { get; set; } = string.Empty;
        public string TierEnchant { get; set; } = string.Empty;
        public string QualityName { get; set; } = string.Empty;
        public double? BmBid { get; set; }
        public double? BmAgeSeconds { get; set; }
        public double? NetProfit { get; set; }
        public bool Estimated { get; set; }
        public string City { get; set; } = string.Empty;
        public double? CityAsk { get; set; }
        public double? CityAgeSeconds { get; set; }

        /// <summary>Highest city price that still passes the user's profit and margin filters; null when unknown.</summary>
        public double? MaxBuy { get; set; }

        /// <summary>Age of the older of the two prices, or null when neither is known.</summary>
        public double? OlderAgeSeconds
        {
            get
            {
                if (BmAgeSeconds.HasValue && CityAgeSeconds.HasValue)
                    return Math.Max(BmAgeSeconds.Value, CityAgeSeconds.Value);
                return BmAgeSeconds ?? CityAgeSeconds;
            }
        }

        /// <summary>"Master's Bow · T6.1 · Good".</summary>
        public string Title
        {
            get
            {
                var parts = new List<string> { Name };
                if (TierEnchant.Length > 0) parts.Add("T" + TierEnchant);
                if (QualityName.Length > 0) parts.Add(QualityName);
                return string.Join(" · ", parts);
            }
        }

        /// <summary>"Buy at most 125,000 in Martlock" (or "Buy in Martlock" when Siphoned sends no cap).</summary>
        public string BuyLine
        {
            get
            {
                var where = City.Length > 0 ? " in " + City : string.Empty;
                return MaxBuy.HasValue ? "Buy at most " + Formatting.Silver(Math.Floor(MaxBuy.Value)) + where : "Buy" + where;
            }
        }

        /// <summary>"Listed 120,000 → Black Market 160,000": the city's cheapest listing and the Black Market order.</summary>
        public string PriceLine
        {
            get
            {
                var sell = "Black Market" + (BmBid.HasValue ? " " + Formatting.Silver(BmBid.Value) : string.Empty);
                return CityAsk.HasValue ? "Listed " + Formatting.Silver(CityAsk.Value) + " → " + sell : sell;
            }
        }

        /// <summary>"+38,000".</summary>
        public string ProfitText => NetProfit.HasValue ? Formatting.SignedSilver(NetProfit.Value) : string.Empty;
    }

    public sealed class SiphonedSnapshot
    {
        public SiphonedSnapshot(SiphonedState state, int? port, string? server, IReadOnlyList<BmOpportunity> opportunities, DateTime fetchedUtc, string message)
        {
            State = state;
            Port = port;
            Server = server;
            Opportunities = opportunities;
            FetchedUtc = fetchedUtc;
            Message = message;
        }

        public SiphonedState State { get; }
        public int? Port { get; }

        /// <summary><c>west</c>, <c>europe</c> or <c>east</c>; null when unknown.</summary>
        public string? Server { get; }

        public string ServerName => SiphonedClient.ServerDisplayName(Server);
        public IReadOnlyList<BmOpportunity> Opportunities { get; }
        public DateTime FetchedUtc { get; }

        /// <summary>Human-readable state for the status line / panel.</summary>
        public string Message { get; }
    }

    /// <summary>
    /// Talks to the local Siphoned server over HTTP on 127.0.0.1 only (no proxy, 3 s timeout).
    /// All methods block on the network; call them off the UI thread (the async wrappers do).
    /// </summary>
    public sealed class SiphonedClient
    {
        public const int FirstPort = 8790;
        public const int LastPort = 8829;
        public const int MaxOpportunities = 40;
        public const string NotRunningMessage = "Siphoned is not running.";

        private readonly IReadOnlyList<int> _scanPorts;
        private readonly int _timeoutMs;
        private readonly object _lock = new object();
        private int? _port;

        public SiphonedClient(string? root, IReadOnlyList<int>? scanPorts = null, int timeoutMs = 3000)
        {
            Root = root;
            _scanPorts = scanPorts ?? Enumerable.Range(FirstPort, LastPort - FirstPort + 1).ToList();
            _timeoutMs = timeoutMs;
        }

        public string? Root { get; }

        public int? CachedPort
        {
            get { lock (_lock) return _port; }
        }

        public string? LauncherPath => Root == null ? null : Path.Combine(SiphonedPaths.DataDirectory(Root), "launcher.json");

        public string? StartScriptPath => Root == null ? null : Path.Combine(Root, "Siphoned.pyw");

        public bool CanStart => StartScriptPath is string p && File.Exists(p);

        public static string ServerDisplayName(string? server)
        {
            switch ((server ?? string.Empty).ToLowerInvariant())
            {
                case "west": return "Americas";
                case "europe": return "Europe";
                case "east": return "Asia";
                default: return string.Empty;
            }
        }

        public Task<SiphonedSnapshot> RefreshAsync() => Task.Run(() => Refresh());

        /// <summary>Starts Siphoned windowless through the shell (<c>Siphoned.pyw</c>).</summary>
        public void StartSiphoned()
        {
            var script = StartScriptPath;
            if (script == null || !File.Exists(script))
                throw new FileNotFoundException("Siphoned.pyw was not found.", script);
            var psi = new ProcessStartInfo(script)
            {
                UseShellExecute = true,
                WorkingDirectory = Root!,
            };
            Process.Start(psi)?.Dispose();
        }

        /// <summary>Finds the Siphoned port: launcher.json first, then a scan of 8790–8829. Null when not running.</summary>
        public int? Discover()
        {
            int? cached = CachedPort;
            if (cached.HasValue && IsOurSiphoned(cached.Value))
                return cached;

            int? found = null;
            int? launcherPort = ReadLauncherPort();
            if (launcherPort.HasValue && launcherPort != cached && IsOurSiphoned(launcherPort.Value))
            {
                found = launcherPort;
            }
            else
            {
                var candidates = _scanPorts.Where(p => p != launcherPort && p != cached).ToList();
                // Dedicated threads: a refused localhost connect takes ~2 s on Windows, so probe all ports at once.
                var probes = candidates
                    .Select(p => Task.Factory.StartNew(() => IsOurSiphoned(p), CancellationToken.None, TaskCreationOptions.LongRunning, TaskScheduler.Default))
                    .ToArray();
                Task.WaitAll(probes);
                for (int i = 0; i < candidates.Count; i++)
                {
                    if (probes[i].Result)
                    {
                        found = candidates[i];
                        break;
                    }
                }
            }
            lock (_lock) _port = found;
            return found;
        }

        public SiphonedSnapshot Refresh()
        {
            var now = DateTime.UtcNow;
            int? port = Discover();
            if (!port.HasValue)
                return new SiphonedSnapshot(SiphonedState.NotRunning, null, null, Array.Empty<BmOpportunity>(), now, NotRunningMessage);

            var app = GetJson(port.Value, "/api/app") as IDictionary<string, object>;
            if (app == null)
            {
                lock (_lock) _port = null;
                return new SiphonedSnapshot(SiphonedState.NotRunning, null, null, Array.Empty<BmOpportunity>(), now, NotRunningMessage);
            }
            string? server = NormalizeServer(app.TryGetValue("server", out var sv) ? sv as string : null);

            var path = "/api/bm/state" + (server != null ? "?server=" + Uri.EscapeDataString(server) : string.Empty);
            var state = GetJson(port.Value, path) as IDictionary<string, object>;
            if (state == null)
                return new SiphonedSnapshot(SiphonedState.Error, port, server, Array.Empty<BmOpportunity>(), now, "Siphoned did not return Black Market data.");
            server ??= NormalizeServer(state.TryGetValue("server", out var ss) ? ss as string : null);

            var rows = state.TryGetValue("rows", out var r) ? r as IEnumerable : null;
            var list = ParseOpportunities(rows);
            var name = ServerDisplayName(server);
            var msg = "Siphoned connected" + (name.Length > 0 ? " · " + name : string.Empty);
            return new SiphonedSnapshot(SiphonedState.Ready, port, server, list, now, msg);
        }

        /// <summary>Eligible rows sorted by net profit (highest first), at most <paramref name="max"/>.</summary>
        public static IReadOnlyList<BmOpportunity> ParseOpportunities(IEnumerable? rows, int max = MaxOpportunities)
        {
            if (rows == null || rows is string)
                return Array.Empty<BmOpportunity>();
            var result = new List<BmOpportunity>();
            foreach (var item in rows)
            {
                if (!(item is IDictionary<string, object> row))
                    continue;
                if (!(row.TryGetValue("eligible", out var el) && el is bool eligible && eligible))
                    continue;
                var o = new BmOpportunity
                {
                    Name = Str(row, "name"),
                    TierEnchant = Str(row, "tier_enchant"),
                    QualityName = Str(row, "quality_name"),
                    BmBid = Num(row, "bm_bid"),
                    BmAgeSeconds = Num(row, "bm_age_seconds"),
                    NetProfit = Num(row, "net_profit"),
                    Estimated = row.TryGetValue("estimated", out var est) && est is bool b && b,
                };
                var maxBuy = Num(row, "max_buy");
                o.MaxBuy = maxBuy > 0 ? maxBuy : null;
                if (o.Name.Length == 0)
                    o.Name = Str(row, "item_id");
                if (o.Name.Length == 0)
                    continue;
                if (row.TryGetValue("best_city", out var bc) && bc is IDictionary<string, object> city)
                {
                    o.City = Str(city, "city");
                    o.CityAsk = Num(city, "ask");
                    o.CityAgeSeconds = Num(city, "age_seconds");
                }
                result.Add(o);
            }
            return result
                .OrderByDescending(o => o.NetProfit.HasValue)
                .ThenByDescending(o => o.NetProfit ?? 0)
                .Take(Math.Max(0, max))
                .ToList();
        }

        /// <summary>True when the server on <paramref name="port"/> is Siphoned serving this install's data folder.</summary>
        public bool IsOurSiphoned(int port)
        {
            if (!(GetJson(port, "/api/health") is IDictionary<string, object> health))
                return false;
            if (!(health.TryGetValue("service", out var svc) && svc is string s && s == "Siphoned"))
                return false;
            if (Root == null)
                return true;
            var dataDir = health.TryGetValue("data_dir", out var dd) ? dd as string : null;
            return SamePath(dataDir, SiphonedPaths.DataDirectory(Root));
        }

        public static bool SamePath(string? a, string? b)
        {
            if (string.IsNullOrWhiteSpace(a) || string.IsNullOrWhiteSpace(b))
                return false;
            try
            {
                var fa = Path.GetFullPath(a).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                var fb = Path.GetFullPath(b).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                return string.Equals(fa, fb, StringComparison.OrdinalIgnoreCase);
            }
            catch (Exception ex) when (ex is ArgumentException || ex is NotSupportedException || ex is PathTooLongException || ex is System.Security.SecurityException)
            {
                return false;
            }
        }

        private int? ReadLauncherPort()
        {
            var path = LauncherPath;
            if (path == null)
                return null;
            try
            {
                if (!File.Exists(path))
                    return null;
                var obj = new JavaScriptSerializer().DeserializeObject(File.ReadAllText(path, Encoding.UTF8)) as IDictionary<string, object>;
                if (obj != null && obj.TryGetValue("port", out var p) && p is int port && port > 0 && port < 65536)
                    return port;
            }
            catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException || ex is ArgumentException || ex is InvalidOperationException)
            {
            }
            return null;
        }

        private object? GetJson(int port, string pathAndQuery)
        {
            var text = Get(port, pathAndQuery);
            if (text == null)
                return null;
            try
            {
                return new JavaScriptSerializer { MaxJsonLength = int.MaxValue, RecursionLimit = 64 }.DeserializeObject(text);
            }
            catch (Exception ex) when (ex is ArgumentException || ex is InvalidOperationException)
            {
                return null;
            }
        }

        private string? Get(int port, string pathAndQuery)
        {
            try
            {
                var request = (HttpWebRequest)WebRequest.Create(new Uri("http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + pathAndQuery));
                request.Proxy = null;
                request.Method = "GET";
                request.Timeout = _timeoutMs;
                request.ReadWriteTimeout = _timeoutMs;
                request.Accept = "application/json";
                request.KeepAlive = false;
                using (var response = (HttpWebResponse)request.GetResponse())
                using (var stream = response.GetResponseStream())
                using (var reader = new StreamReader(stream, Encoding.UTF8))
                {
                    if (response.StatusCode != HttpStatusCode.OK)
                        return null;
                    return reader.ReadToEnd();
                }
            }
            catch (Exception ex) when (ex is WebException || ex is IOException || ex is ProtocolViolationException || ex is InvalidOperationException || ex is UriFormatException)
            {
                return null;
            }
        }

        private static string? NormalizeServer(string? s)
        {
            var v = (s ?? string.Empty).Trim().ToLowerInvariant();
            return v == "west" || v == "europe" || v == "east" ? v : null;
        }

        private static string Str(IDictionary<string, object> d, string key)
        {
            return d.TryGetValue(key, out var v) && v != null ? Convert.ToString(v, CultureInfo.InvariantCulture)?.Trim() ?? string.Empty : string.Empty;
        }

        private static double? Num(IDictionary<string, object> d, string key)
        {
            if (!d.TryGetValue(key, out var v) || v == null || v is bool || v is string || !(v is IConvertible c))
                return null;
            try
            {
                double x = c.ToDouble(CultureInfo.InvariantCulture);
                return double.IsNaN(x) || double.IsInfinity(x) ? (double?)null : x;
            }
            catch (Exception ex) when (ex is FormatException || ex is InvalidCastException || ex is OverflowException)
            {
                return null;
            }
        }
    }

    /// <summary>Display formatting shared by the panel and tests.</summary>
    public static class Formatting
    {
        public static string Silver(double value) => Math.Round(value).ToString("N0", CultureInfo.InvariantCulture);

        public static string SignedSilver(double value)
        {
            var rounded = Math.Round(value);
            return (rounded >= 0 ? "+" : "−") + Math.Abs(rounded).ToString("N0", CultureInfo.InvariantCulture);
        }

        /// <summary>"40 s", "5 min", "3 h", "2 d".</summary>
        public static string Age(double seconds)
        {
            if (seconds < 0 || double.IsNaN(seconds))
                seconds = 0;
            if (seconds < 60) return ((int)seconds).ToString(CultureInfo.InvariantCulture) + " s";
            if (seconds < 3600) return ((int)(seconds / 60)).ToString(CultureInfo.InvariantCulture) + " min";
            if (seconds < 86400) return ((int)(seconds / 3600)).ToString(CultureInfo.InvariantCulture) + " h";
            return ((int)(seconds / 86400)).ToString(CultureInfo.InvariantCulture) + " d";
        }

        /// <summary>"Updated just now" / "Updated 2 min ago".</summary>
        public static string Updated(TimeSpan ago)
        {
            if (ago.TotalSeconds < 45)
                return "Updated just now";
            return "Updated " + Age(ago.TotalSeconds) + " ago";
        }

        /// <summary>"Checked 14:05": when Siphoned was last asked (local time), for states without a data age.</summary>
        public static string Checked(DateTime fetchedUtc)
        {
            return "Checked " + fetchedUtc.ToLocalTime().ToString("HH:mm", CultureInfo.InvariantCulture);
        }
    }
}
