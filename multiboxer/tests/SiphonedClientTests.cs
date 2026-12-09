using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using AlbionMultiboxer;

namespace Multiboxer.Tests
{
    /// <summary>Tiny Siphoned stand-in on 127.0.0.1 (HttpListener). Routes match path+query first, then path.</summary>
    internal sealed class StubServer : IDisposable
    {
        private readonly HttpListener _listener = new HttpListener();
        private readonly Thread _thread;
        private readonly object _lock = new object();
        private readonly Dictionary<string, string> _routes = new Dictionary<string, string>(StringComparer.Ordinal);
        private readonly List<string> _requests = new List<string>();

        public StubServer()
        {
            Port = FreePort();
            _listener.Prefixes.Add("http://127.0.0.1:" + Port.ToString(CultureInfo.InvariantCulture) + "/");
            _listener.Start();
            _thread = new Thread(Loop) { IsBackground = true, Name = "stub-" + Port };
            _thread.Start();
        }

        public int Port { get; }

        public IReadOnlyList<string> Requests
        {
            get { lock (_lock) return _requests.ToList(); }
        }

        public StubServer Route(string pathAndQuery, object body)
        {
            var json = body as string ?? new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.Serialize(body);
            lock (_lock) _routes[pathAndQuery] = json;
            return this;
        }

        public StubServer Health(string dataDir, string service = "Siphoned")
        {
            return Route("/api/health", new Dictionary<string, object> { ["ok"] = true, ["service"] = service, ["version"] = "4.0.0", ["data_dir"] = dataDir });
        }

        public static int FreePort()
        {
            var l = new TcpListener(IPAddress.Loopback, 0);
            l.Start();
            int port = ((IPEndPoint)l.LocalEndpoint).Port;
            l.Stop();
            return port;
        }

        private void Loop()
        {
            while (_listener.IsListening)
            {
                HttpListenerContext ctx;
                try
                {
                    ctx = _listener.GetContext();
                }
                catch (Exception ex) when (ex is HttpListenerException || ex is ObjectDisposedException || ex is InvalidOperationException)
                {
                    return;
                }
                try
                {
                    var key = ctx.Request.Url!.PathAndQuery;
                    string? body;
                    lock (_lock)
                    {
                        _requests.Add(key);
                        if (!_routes.TryGetValue(key, out body))
                            _routes.TryGetValue(ctx.Request.Url.AbsolutePath, out body);
                    }
                    var bytes = Encoding.UTF8.GetBytes(body ?? "{\"error\":\"not found\"}");
                    ctx.Response.StatusCode = body == null ? 404 : 200;
                    ctx.Response.ContentType = "application/json";
                    ctx.Response.ContentLength64 = bytes.Length;
                    ctx.Response.OutputStream.Write(bytes, 0, bytes.Length);
                    ctx.Response.Close();
                }
                catch (Exception ex) when (ex is HttpListenerException || ex is IOException || ex is ObjectDisposedException)
                {
                }
            }
        }

        public void Dispose()
        {
            try
            {
                _listener.Stop();
                _listener.Close();
            }
            catch (ObjectDisposedException)
            {
            }
            _thread.Join(2000);
        }
    }

    public static class SiphonedClientTests
    {
        private static string MakeRoot(TempDir tmp, int? launcherPort)
        {
            var root = tmp.Combine("Siphoned");
            Directory.CreateDirectory(Path.Combine(root, "data"));
            File.WriteAllText(Path.Combine(root, "Siphoned.bat"), "@echo off");
            if (launcherPort.HasValue)
                File.WriteAllText(Path.Combine(root, "data", "launcher.json"), "{\"port\": " + launcherPort.Value + "}");
            return root;
        }

        private static Dictionary<string, object?> Row(string name, double? profit, bool eligible, bool estimated = false)
        {
            return new Dictionary<string, object?>
            {
                ["item_id"] = "T6_" + name.ToUpperInvariant().Replace(' ', '_'),
                ["name"] = name,
                ["tier_enchant"] = "6.1",
                ["quality_name"] = "Good",
                ["bm_bid"] = 160000.0,
                ["bm_age_seconds"] = 120.0,
                ["net_profit"] = profit,
                ["eligible"] = eligible,
                ["estimated"] = estimated,
                ["best_city"] = new Dictionary<string, object?> { ["city"] = "Martlock", ["ask"] = 120000.0, ["age_seconds"] = 7200.0 },
            };
        }

        public static void DiscoversViaLauncherJsonWhenDataDirMatches()
        {
            using (var tmp = new TempDir())
            using (var stub = new StubServer())
            {
                var root = MakeRoot(tmp, stub.Port);
                // Case and trailing separator differences still match the same folder.
                stub.Health(Path.Combine(root, "data").ToUpperInvariant() + "\\");
                var client = new SiphonedClient(root, scanPorts: new int[0]);
                Assert.Equal((int?)stub.Port, client.Discover(), "launcher.json port accepted");
                Assert.Equal((int?)stub.Port, client.CachedPort, "port cached");
            }
        }

        public static void FallsBackToScanWhenLauncherServerIsAnotherInstall()
        {
            using (var tmp = new TempDir())
            using (var other = new StubServer())
            using (var wrongService = new StubServer())
            using (var ours = new StubServer())
            {
                var root = MakeRoot(tmp, other.Port);
                other.Health(tmp.Combine("SomeOtherCopy", "data"));
                wrongService.Health(Path.Combine(root, "data"), service: "NotSiphoned");
                ours.Health(Path.Combine(root, "data"));
                var scan = new[] { other.Port, wrongService.Port, ours.Port };
                var client = new SiphonedClient(root, scanPorts: scan);
                Assert.Equal((int?)ours.Port, client.Discover(), "scan finds the server with our data_dir");
                Assert.True(other.Requests.Contains("/api/health"), "launcher port was checked first");
            }
        }

        public static void FallsBackToScanWhenLauncherJsonMissingOrBroken()
        {
            using (var tmp = new TempDir())
            using (var ours = new StubServer())
            {
                var root = MakeRoot(tmp, null);
                ours.Health(Path.Combine(root, "data"));
                var client = new SiphonedClient(root, scanPorts: new[] { StubServer.FreePort(), ours.Port });
                Assert.Equal((int?)ours.Port, client.Discover(), "found without launcher.json");

                File.WriteAllText(Path.Combine(root, "data", "launcher.json"), "{broken");
                var again = new SiphonedClient(root, scanPorts: new[] { ours.Port });
                Assert.Equal((int?)ours.Port, again.Discover(), "found despite a broken launcher.json");
            }
        }

        public static void OpportunitiesFilteredSortedTop40()
        {
            using (var tmp = new TempDir())
            using (var stub = new StubServer())
            {
                var root = MakeRoot(tmp, stub.Port);
                stub.Health(Path.Combine(root, "data"));
                stub.Route("/api/app", new Dictionary<string, object> { ["background"] = true, ["server"] = "europe" });

                var rows = new List<object>();
                var rng = new Random(7);
                for (int i = 0; i < 60; i++)
                    rows.Add(Row("Item " + i, rng.Next(1000, 900000), true, i % 3 == 0));
                for (int i = 0; i < 10; i++)
                    rows.Add(Row("Ineligible " + i, 5000000 + i, false));
                rows.Add(new Dictionary<string, object?> { ["name"] = "Bare", ["eligible"] = true, ["net_profit"] = 950000.0 });
                rows.Add(new Dictionary<string, object?> { ["name"] = "Nulls", ["eligible"] = true, ["net_profit"] = null, ["best_city"] = null, ["bm_bid"] = null, ["tier_enchant"] = null });
                rows.Add(new Dictionary<string, object?> { ["name"] = "No flag", ["net_profit"] = 9999999.0 });
                stub.Route("/api/bm/state?server=europe", new Dictionary<string, object> { ["server"] = "europe", ["rows"] = rows });
                stub.Route("/api/bm/state", new Dictionary<string, object> { ["server"] = "west", ["rows"] = new object[0] });

                var snap = new SiphonedClient(root, scanPorts: new int[0]).RefreshAsync().Result;
                Assert.Equal(SiphonedState.Ready, snap.State, "ready");
                Assert.Equal("europe", snap.Server, "server from /api/app");
                Assert.Equal("Europe", snap.ServerName, "display name");
                Assert.True(stub.Requests.Contains("/api/bm/state?server=europe"), "asked for the selected server");
                Assert.Equal(40, snap.Opportunities.Count, "top 40");
                Assert.True(snap.Opportunities.All(o => !o.Name.StartsWith("Ineligible") && o.Name != "No flag"), "only eligible rows");
                for (int i = 1; i < snap.Opportunities.Count; i++)
                    Assert.True(snap.Opportunities[i - 1].NetProfit >= snap.Opportunities[i].NetProfit, "sorted by net profit desc at " + i);
                Assert.Equal("Bare", snap.Opportunities[0].Name, "highest profit first even with missing fields");
                Assert.True(snap.Opportunities.Any(o => o.Estimated), "estimated flag carried");
            }
        }

        public static void MissingAndNullFieldsTolerated()
        {
            var rows = new JavaScriptSerializer().DeserializeObject(
                "[{\"eligible\":true,\"name\":\"Only name\"}," +
                "{\"eligible\":true,\"name\":null,\"item_id\":\"T4_BAG\",\"net_profit\":\"oops\",\"best_city\":\"Martlock\"}," +
                "{\"eligible\":true}," +
                "{\"eligible\":\"true\",\"name\":\"String flag\"}," +
                "42, null," +
                "{\"eligible\":true,\"name\":\"Full\",\"tier_enchant\":\"6.1\",\"quality_name\":\"Good\",\"bm_bid\":160000,\"bm_age_seconds\":30," +
                "\"net_profit\":38000,\"estimated\":true,\"best_city\":{\"city\":\"Martlock\",\"ask\":120000,\"age_seconds\":7200}}]") as System.Collections.IEnumerable;
            var list = SiphonedClient.ParseOpportunities(rows);
            Assert.Equal(3, list.Count, "rows without any name and non-object rows skipped");
            var full = list[0];
            Assert.Equal("Full", full.Name, "row with profit sorts first");
            Assert.Equal("Master's Bow · T6.1 · Good", new BmOpportunity { Name = "Master's Bow", TierEnchant = "6.1", QualityName = "Good" }.Title, "title format");
            Assert.Equal("Full · T6.1 · Good", full.Title, "title from row");
            Assert.Equal("Buy in Martlock", full.BuyLine, "buy line without a max_buy field");
            Assert.True(full.MaxBuy == null, "no max_buy field = no cap");
            Assert.Equal("Listed 120,000 → Black Market 160,000", full.PriceLine, "price line format");
            Assert.Equal("+38,000", full.ProfitText, "profit format");
            Assert.True(full.Estimated, "estimate tag");
            Assert.Near(7200, full.OlderAgeSeconds ?? -1, 1e-9, "older price age");
            Assert.Equal("2 h", Formatting.Age(full.OlderAgeSeconds!.Value), "age text");

            var bare = list.First(o => o.Name == "Only name");
            Assert.Equal("Only name", bare.Title, "title without tier/quality");
            Assert.Equal("Buy", bare.BuyLine, "buy line without city or cap");
            Assert.Equal("Black Market", bare.PriceLine, "price line without prices");
            Assert.Equal(string.Empty, bare.ProfitText, "no profit text");
            Assert.True(bare.OlderAgeSeconds == null, "no age");
            var bag = list.First(o => o.Name == "T4_BAG");
            Assert.True(bag.NetProfit == null && bag.City.Length == 0, "wrong-typed fields ignored");

            Assert.Equal(0, SiphonedClient.ParseOpportunities(null).Count, "null rows");
        }

        public static void MaxBuyShownWhenPresentAndToleratedWhenNot()
        {
            var rows = new JavaScriptSerializer().DeserializeObject(
                "[{\"eligible\":true,\"name\":\"Capped\",\"net_profit\":50,\"max_buy\":125000,\"bm_bid\":160000," +
                "\"best_city\":{\"city\":\"Martlock\",\"ask\":120000}}," +
                "{\"eligible\":true,\"name\":\"Fraction\",\"net_profit\":40,\"max_buy\":99999.9}," +
                "{\"eligible\":true,\"name\":\"Null cap\",\"net_profit\":30,\"max_buy\":null,\"best_city\":{\"city\":\"Lymhurst\"}}," +
                "{\"eligible\":true,\"name\":\"Zero cap\",\"net_profit\":20,\"max_buy\":0}," +
                "{\"eligible\":true,\"name\":\"Negative cap\",\"net_profit\":10,\"max_buy\":-5}," +
                "{\"eligible\":true,\"name\":\"Text cap\",\"net_profit\":5,\"max_buy\":\"125000\"}]") as System.Collections.IEnumerable;
            var list = SiphonedClient.ParseOpportunities(rows);
            Assert.Equal(6, list.Count, "every row kept whatever its max_buy");

            var capped = list.Single(o => o.Name == "Capped");
            Assert.Equal((double?)125000, capped.MaxBuy, "max_buy parsed");
            Assert.Equal("Buy at most 125,000 in Martlock", capped.BuyLine, "second line shows the cap");
            Assert.Equal("Listed 120,000 → Black Market 160,000", capped.PriceLine, "prices on the third line");

            Assert.Equal("Buy at most 99,999", list.Single(o => o.Name == "Fraction").BuyLine, "cap rounded down, never up");
            Assert.Equal("Buy in Lymhurst", list.Single(o => o.Name == "Null cap").BuyLine, "null cap tolerated");
            foreach (var name in new[] { "Null cap", "Zero cap", "Negative cap", "Text cap" })
                Assert.True(list.Single(o => o.Name == name).MaxBuy == null, name + " = no cap");
        }

        public static void CheckedTimeIsTheFetchTimeNotNow()
        {
            var fetched = new DateTime(2026, 10, 26, 9, 5, 0, DateTimeKind.Utc);
            var expected = "Checked " + fetched.ToLocalTime().ToString("HH:mm", CultureInfo.InvariantCulture);
            Assert.Equal(expected, Formatting.Checked(fetched), "local time of the fetch");
        }

        public static void ServerFieldMissingFallsBackToBmStateServer()
        {
            using (var tmp = new TempDir())
            using (var stub = new StubServer())
            {
                var root = MakeRoot(tmp, stub.Port);
                stub.Health(Path.Combine(root, "data"));
                stub.Route("/api/app", new Dictionary<string, object> { ["background"] = true });
                stub.Route("/api/bm/state", new Dictionary<string, object> { ["server"] = "east", ["rows"] = new object[0] });
                var snap = new SiphonedClient(root, scanPorts: new int[0]).Refresh();
                Assert.Equal(SiphonedState.Ready, snap.State, "ready");
                Assert.Equal("Asia", snap.ServerName, "east = Asia");
                Assert.True(stub.Requests.Contains("/api/bm/state"), "asked without a server parameter");
                Assert.Equal(0, snap.Opportunities.Count, "no rows");
                Assert.Equal("Americas", SiphonedClient.ServerDisplayName("west"), "west = Americas");
            }
        }

        public static void SiphonedDownGivesNotRunning()
        {
            using (var tmp = new TempDir())
            {
                int closed = StubServer.FreePort();
                var root = MakeRoot(tmp, closed);
                var client = new SiphonedClient(root, scanPorts: new[] { closed, StubServer.FreePort() });
                var snap = client.Refresh();
                Assert.Equal(SiphonedState.NotRunning, snap.State, "not running");
                Assert.Equal("Siphoned is not running.", snap.Message, "clear message");
                Assert.Equal(0, snap.Opportunities.Count, "no rows");
                Assert.True(snap.Port == null && client.CachedPort == null, "no port");
                Assert.True(client.CanStart == false, "no Siphoned.pyw in the temp root");
            }
        }

        public static void ServerStoppingAfterDiscoveryGivesNotRunning()
        {
            using (var tmp = new TempDir())
            {
                string root;
                SiphonedClient client;
                using (var stub = new StubServer())
                {
                    root = MakeRoot(tmp, stub.Port);
                    stub.Health(Path.Combine(root, "data"));
                    client = new SiphonedClient(root, scanPorts: new int[0]);
                    Assert.Equal((int?)stub.Port, client.Discover(), "discovered while running");
                }
                var snap = client.Refresh();
                Assert.Equal(SiphonedState.NotRunning, snap.State, "stopped server detected");
                Assert.True(client.CachedPort == null, "cached port dropped");
            }
        }
    }
}
